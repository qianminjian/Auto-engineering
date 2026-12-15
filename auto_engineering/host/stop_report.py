"""宿主会话结束时的有限、可恢复 Stop Report。"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from auto_engineering.host.host_run_lease import HostRunLeaseError
from auto_engineering.host.runtime_driver import (
    HostRunLease,
    HostRunLeaseStore,
    continuation_recovery_contract,
    fencing_token_for,
)
from auto_engineering.host.stop_report_errors import HostStopReportError
from auto_engineering.host.stop_report_index import (
    read_reports_for_action,
    record_report,
)
from auto_engineering.host.stop_report_recovery import owner_report_lease_is_inactive

HOST_RUNTIME_PROTOCOL_ERROR = "HOST_RUNTIME_PROTOCOL_ERROR"
HOST_PROVIDER_STREAM_IDLE_TIMEOUT = "HOST_PROVIDER_STREAM_IDLE_TIMEOUT"
HOST_PROVIDER_USAGE_LIMIT = "HOST_PROVIDER_USAGE_LIMIT"
HOST_STOP_REASON_CODES = frozenset({
    HOST_RUNTIME_PROTOCOL_ERROR,
    HOST_PROVIDER_STREAM_IDLE_TIMEOUT,
    HOST_PROVIDER_USAGE_LIMIT,
    "HOST_PROCESS_INTERRUPTED",
    "HOST_PROCESS_IDLE_TIMEOUT",
    "HOST_PROCESS_TIMEOUT",
    "HOST_PROTOCOL_FAILURE",
    "HOST_PROTOCOL_RETRY_EXHAUSTED",
    "HOST_COORDINATOR_POLL_LIMIT",
    "HOST_WORKER_ATTESTATION_MISSING",
    "HOST_WORKER_ARTIFACT_REPAIRABLE",
})
_MAX_REASON_LENGTH = 128
_STREAM_IDLE_TIMEOUT = re.compile(r"\bstream\s+idle\s+timeout\b", re.IGNORECASE)


def classify_host_observation(value: object) -> str | None:
    """把已知的上游宿主错误文本归一为稳定错误码。"""

    if value == HOST_PROVIDER_STREAM_IDLE_TIMEOUT:
        return HOST_PROVIDER_STREAM_IDLE_TIMEOUT
    if isinstance(value, str) and _STREAM_IDLE_TIMEOUT.search(value):
        return HOST_PROVIDER_STREAM_IDLE_TIMEOUT
    return None


@dataclass(frozen=True, slots=True)
class HostStopReport:
    """描述宿主结束时尚未完成的唯一 Action，不携带 transcript 或业务正文。"""

    schema_version: str
    thread_id: str
    action_message_id: str
    platform: str
    host_session_id: str
    build_id: str
    disposition: str
    termination_category: str
    reason_code: str
    last_host_observation: dict[str, str]
    lease_cleared: bool
    next_operation: dict[str, object]
    continuation: dict[str, object]

    @classmethod
    def from_lease(
        cls,
        lease: HostRunLease,
        *,
        event_name: str,
        termination_category: str,
        reason: str,
        lease_cleared: bool,
        reason_code: str = HOST_RUNTIME_PROTOCOL_ERROR,
    ) -> HostStopReport:
        return cls(
            schema_version="1.0",
            thread_id=lease.thread_id,
            action_message_id=lease.action_message_id,
            platform=lease.platform,
            host_session_id=lease.host_session_id,
            build_id=lease.build_id,
            disposition=lease.disposition,
            termination_category=termination_category,
            reason_code=reason_code,
            last_host_observation={
                "event": event_name,
                "reason": reason[:_MAX_REASON_LENGTH],
            },
            lease_cleared=lease_cleared,
            next_operation={
                "operation": "resume_active_action",
                "thread_id": lease.thread_id,
                "argv": ["dev-loop", "--resume", lease.thread_id],
            },
            continuation=continuation_recovery_contract(lease),
        )

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class HostStopReportStore:
    """按 Action/宿主会话身份保存不可变 Stop Report。"""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root.resolve()
        self.root = self.project_root / ".ae-state" / "host-runtime" / "stop-reports"
        self.index_path = self.root.parent / "stop-report-index.json"

    @staticmethod
    def _report_name(report: HostStopReport) -> str:
        identity = (
            f"{report.thread_id}:{report.action_message_id}:"
            f"{report.host_session_id}:{report.build_id}"
        )
        return f"{hashlib.sha256(identity.encode('utf-8')).hexdigest()}.json"

    def path_for(self, report: HostStopReport) -> Path:
        return self.root / self._report_name(report)

    def save(self, report: HostStopReport) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.path_for(report)
        record_report(self.root, self.index_path, path, report.to_dict())
        return path

    def latest_generation_for_action(
        self, *, thread_id: str, action_message_id: str
    ) -> int | None:
        """从已有 Stop Report 恢复该 Action 的最高宿主执行代际。"""

        reports = self._validated_reports_for_action(thread_id, action_message_id)
        generations = [generation for _, _, generation in reports]
        return max(generations) if generations else None

    def latest_platform_for_action(
        self, *, thread_id: str, action_message_id: str
    ) -> str | None:
        """仅从已索引且完整校验的 Action 报告恢复宿主平台。"""

        reports = read_reports_for_action(
            self.root, self.index_path, thread_id, action_message_id
        )
        candidates: list[tuple[int, str]] = []
        for payload, modified in reports:
            if (
                payload.get("disposition") != "CONTINUE"
                or not owner_report_lease_is_inactive(self.project_root, payload)
            ):
                continue
            platform = payload.get("platform")
            if platform not in {"codex", "claude-code", "codebuddy"}:
                raise HostStopReportError("HOST_STOP_REPORT_PLATFORM_INVALID")
            candidates.append((modified, platform))
        if not candidates:
            return None
        return max(candidates, key=lambda item: item[0])[1]

    def owner_termination_proven_for_action(
        self,
        *,
        thread_id: str,
        action_message_id: str,
        execution_generation: int,
        current_session_id: str | None,
        expected_build_id: str,
        expected_owner_session_id: str | None = None,
        expected_platform: str | None = None,
        expected_fencing_token: str | None = None,
    ) -> bool:
        """确认匹配 Action 的 owner 已正常结束并放弃 CONTINUE lease。

        恢复时传入当前 session id；Claude 的适配器重启会复用同一逻辑 session
        id，因此只要匹配的 HostProcessExit 已证明旧进程退出，即可接受相同 id。
        迟到的 SubagentStop 没有活跃 owner session 时可传 ``None``，但必须同时
        指定预期旧 owner 与宿主平台。
        """

        if current_session_id is None and (
            not expected_owner_session_id or not expected_platform
        ):
            return False
        try:
            reports = self._validated_reports_for_action(thread_id, action_message_id)
        except HostStopReportError:
            # 证明接口以 False 表示“证据不足”；损坏证据绝不能转为肯定证明。
            return False
        matching_generation = [
            (payload, identity)
            for payload, identity, generation in reports
            if generation == execution_generation
        ]
        if not matching_generation:
            return False
        for payload, identity in matching_generation:
            observation = payload.get("last_host_observation")
            host_session_id = payload.get("host_session_id")
            fencing_token = identity.get("fencing_token")
            termination_category = payload.get("termination_category")
            observation_event = (
                observation.get("event")
                if isinstance(observation, Mapping)
                else None
            )
            termination_proven = (
                termination_category in {
                    "host_process_exited",
                    "host_process_exited_with_continue",
                }
                and observation_event == "HostProcessExit"
            )
            try:
                lease_is_inactive = owner_report_lease_is_inactive(
                    self.project_root, payload
                )
            except HostRunLeaseError:
                return False
            if (
                payload.get("schema_version") != "1.0"
                or payload.get("disposition") not in {"CONTINUE", "WAIT_RESOURCE"}
                or payload.get("build_id") != expected_build_id
                or not termination_proven
                or not lease_is_inactive
                or (
                    expected_platform is not None
                    and payload.get("platform") != expected_platform
                )
                or not isinstance(host_session_id, str)
                or not host_session_id
                or (
                    expected_owner_session_id is not None
                    and host_session_id != expected_owner_session_id
                )
                or not isinstance(fencing_token, str)
                or not re.fullmatch(r"[0-9a-f]{64}", fencing_token)
                or expected_fencing_token not in (None, fencing_token)
                or fencing_token
                != fencing_token_for(
                    action_message_id,
                    host_session_id,
                    execution_generation,
                )
            ):
                return False
        return True

    def _validated_reports_for_action(
        self, thread_id: str, action_message_id: str
    ) -> list[tuple[Mapping[str, Any], Mapping[str, Any], int]]:
        reports: list[tuple[Mapping[str, Any], Mapping[str, Any], int]] = []
        indexed = read_reports_for_action(
            self.root, self.index_path, thread_id, action_message_id
        )
        for payload, _ in indexed:
            continuation = payload.get("continuation")
            identity = (
                continuation.get("action_identity")
                if isinstance(continuation, Mapping)
                else None
            )
            if not isinstance(identity, Mapping):
                raise HostStopReportError("HOST_STOP_REPORT_ACTION_IDENTITY_INVALID")
            if (
                identity.get("thread_id") != thread_id
                or identity.get("message_id") != action_message_id
            ):
                raise HostStopReportError("HOST_STOP_REPORT_ACTION_IDENTITY_INVALID")
            raw_generation = identity.get("execution_generation")
            if (
                not isinstance(raw_generation, int)
                or isinstance(raw_generation, bool)
                or raw_generation < 1
            ):
                raise HostStopReportError("HOST_STOP_REPORT_GENERATION_INVALID")
            reports.append((payload, identity, raw_generation))
        return reports


def _bounded_reason(payload: Mapping[str, object]) -> str:
    value = payload.get("reason")
    if not isinstance(value, str) or not value:
        return "unknown"
    classified = classify_host_observation(value)
    if classified is not None:
        return classified
    return value[:_MAX_REASON_LENGTH]


def handle_host_session_end(
    project_root: Path,
    payload: Mapping[str, object],
    *,
    reason_code: str = HOST_RUNTIME_PROTOCOL_ERROR,
    clear_lease: bool = True,
) -> dict[str, object]:
    event_name = payload.get("hook_event_name")
    if event_name not in {"SessionEnd", "StopFailure", "HostProcessExit"}:
        return {"systemMessage": "Auto-Engineering Hook 已安全跳过"}
    termination_category = (
        "session_ended"
        if event_name == "SessionEnd"
        else "host_process_exited"
        if event_name == "HostProcessExit"
        else "host_action_failed"
    )

    session_id = payload.get("session_id")
    normalized_session = session_id if isinstance(session_id, str) else None
    if not normalized_session:
        return {"systemMessage": "Auto-Engineering 宿主会话已结束"}

    lease_store = HostRunLeaseStore(project_root)
    lease = lease_store.load()
    if lease is None or lease.host_session_id != normalized_session:
        return {"systemMessage": "Auto-Engineering 宿主会话已结束"}
    if lease.disposition == "CONTINUE":
        termination_category = (
            "session_ended_with_continue"
            if event_name == "SessionEnd"
            else "host_process_exited_with_continue"
            if event_name == "HostProcessExit"
            else "host_action_failed_with_continue"
        )

    if lease.disposition == "TERMINAL":
        lease_store.clear_if_matches(lease)
        return {"systemMessage": "Auto-Engineering 宿主会话已结束"}

    report = HostStopReport.from_lease(
        lease,
        event_name=event_name,
        termination_category=termination_category,
        reason=_bounded_reason(payload),
        lease_cleared=False,
        reason_code=(
            _bounded_reason(payload)
            if reason_code == HOST_RUNTIME_PROTOCOL_ERROR
            and classify_host_observation(payload.get("reason")) is not None
            else reason_code
        ),
    )
    report_store = HostStopReportStore(project_root)
    report_store.save(report)
    process_exit_confirmed = event_name == "HostProcessExit"
    cleared = (
        lease_store.clear_if_matches(lease)
        if clear_lease and process_exit_confirmed
        else False
    )
    if cleared:
        effective_reason_code = (
            _bounded_reason(payload)
            if reason_code == HOST_RUNTIME_PROTOCOL_ERROR
            and classify_host_observation(payload.get("reason")) is not None
            else reason_code
        )
        report = HostStopReport.from_lease(
            lease,
            event_name=event_name,
            termination_category=termination_category,
            reason=_bounded_reason(payload),
            lease_cleared=True,
            reason_code=effective_reason_code,
        )
        report_store.save(report)
    report_path = report_store.path_for(report)
    return {
        "reason_code": report.reason_code,
        "lease_cleared": cleared,
        "stop_report_path": str(report_path.relative_to(project_root.resolve())),
        "next_operation": report.next_operation,
        "continuation": report.continuation,
        "systemMessage": (
            "Auto-Engineering 宿主已结束；已记录 Stop Report，"
            "请先复查 Core 状态，仅在 disposition=CONTINUE 时恢复"
        ),
    }


__all__ = [
    "HOST_PROVIDER_STREAM_IDLE_TIMEOUT",
    "HOST_RUNTIME_PROTOCOL_ERROR",
    "HOST_STOP_REASON_CODES",
    "HostStopReport",
    "HostStopReportError",
    "HostStopReportStore",
    "classify_host_observation",
    "handle_host_session_end",
]
