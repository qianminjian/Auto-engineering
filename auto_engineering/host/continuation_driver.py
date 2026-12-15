"""宿主进程返回后的自动续驱动纯决策。

该模块只判断是否应再次交给同一宿主命令，不创建 Worker、不调用 Tick，
也不改变 Core 状态。实际启动仍由宿主边界脚本负责。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from auto_engineering.host.host_run_lease import (
    HostRunLease,
    HostRunLeaseError,
    HostRunLeaseStore,
)
from auto_engineering.host.outcome_journal_path import is_safe_action_message_id


def bound_protocol_failure_allows_stop(
    project_root: Path, lease: HostRunLease,
) -> bool:
    """仅凭当前 Action 已固化的协议失败事实允许原宿主正式停止。"""

    from auto_engineering.host.outcome_journal import (
        OutcomeJournal,
        OutcomeJournalTransitionError,
    )

    try:
        record = OutcomeJournal(project_root).load(lease.action_message_id)
    except (OutcomeJournalTransitionError, OSError, ValueError):
        return False
    if not isinstance(record, Mapping):
        return False
    result = record.get("result")
    return (
        record.get("schema_version") == "1.0"
        and record.get("status") == "protocol_failed"
        and record.get("failure_kind") == "protocol"
        and record.get("action_message_id") == lease.action_message_id
        and record.get("core_error_code") == "HOST_PROTOCOL_RETRY_EXHAUSTED"
        and isinstance(result, Mapping)
        and result.get("message_type") == "result"
        and result.get("thread_id") == lease.thread_id
        and result.get("causation_id") == lease.action_message_id
        and result.get("spawned") is False
        and result.get("spawn_error_code") == "HOST_PROTOCOL_FAILURE"
    )


def should_resume_host(
    status: Mapping[str, Any] | None,
    lease: Mapping[str, Any] | None,
    outcome_journal_dir: Path | None = None,
) -> bool:
    """仅在 Core 明确要求继续且仍有 active Action 时允许续跑。

    OutcomeJournal 是宿主交接的事实证据，不是 Loop 状态源。若当前 Action
    的 Result 修复预算已耗尽，继续 resume 只会重复同一个坏路径，必须停下让
    人工修复宿主合同后显式恢复。
    """

    if not isinstance(status, Mapping) or not isinstance(lease, Mapping):
        return False
    try:
        validated_lease = HostRunLease.from_dict(lease)
    except (HostRunLeaseError, TypeError, ValueError):
        return False
    active_action = status.get("active_action")
    next_operation = status.get("next_operation")
    if not isinstance(active_action, Mapping) or not active_action:
        return False
    if not isinstance(next_operation, Mapping):
        return False
    if next_operation.get("operation") != "resume_active_action":
        return False
    extensions = active_action.get("extensions")
    if not isinstance(extensions, Mapping):
        return False
    ae_extension = extensions.get("ae")
    if not isinstance(ae_extension, Mapping):
        return False
    execution_control = ae_extension.get("execution_control")
    if (
        not isinstance(execution_control, Mapping)
        or execution_control.get("disposition") != "CONTINUE"
    ):
        return False
    # CONTINUE 只是执行意图，不是 Action 身份。续驱动前必须确认 status、
    # next_operation 与 lease 指向同一个 thread/action，避免旧宿主租约把新
    # active Action 错误地重新交给宿主。
    status_thread_id = status.get("thread_id")
    active_message_id = active_action.get("message_id")
    operation_thread_id = next_operation.get("thread_id")
    lease_thread_id = validated_lease.thread_id
    lease_message_id = validated_lease.action_message_id
    if not all(
        isinstance(value, str) and value
        for value in (
            status_thread_id,
            active_message_id,
            operation_thread_id,
            lease_thread_id,
            lease_message_id,
        )
    ):
        return False
    if (
        status_thread_id != lease_thread_id
        or operation_thread_id != lease_thread_id
        or active_message_id != lease_message_id
    ):
        return False
    active_generation = active_action.get("execution_generation")
    if (
        not isinstance(active_generation, int)
        or isinstance(active_generation, bool)
        or active_generation != validated_lease.execution_generation
    ):
        return False
    runtime_identity = status.get("runtime_identity")
    if not isinstance(runtime_identity, Mapping):
        return False
    if (
        runtime_identity.get("status") != "match"
        or runtime_identity.get("action_build_id") != validated_lease.build_id
        or runtime_identity.get("current_build_id") != validated_lease.build_id
    ):
        return False
    if isinstance(outcome_journal_dir, Path) and _repair_is_exhausted(
        outcome_journal_dir, active_message_id
    ):
        return False
    return (
        validated_lease.disposition == "CONTINUE"
        and validated_lease.continuation_required is True
        and validated_lease.yield_allowed is False
    )


def continuation_decision(
    status: Mapping[str, Any] | None,
    lease: Mapping[str, Any] | None,
    outcome_journal_dir: Path | None = None,
) -> str:
    """返回 resume、stop 或 blocked，避免把未完成的安全停机报告为成功。"""

    if not isinstance(status, Mapping) or not status:
        return "blocked"
    if status.get("recovery_required") is True or status.get("active_action_error"):
        return "blocked"
    if should_resume_host(status, lease, outcome_journal_dir):
        return "resume"
    active_action = status.get("active_action")
    next_operation = status.get("next_operation")
    if (
        isinstance(active_action, Mapping)
        and active_action
        and isinstance(next_operation, Mapping)
        and next_operation.get("operation") == "resume_active_action"
    ):
        return "blocked"
    if not _has_core_status_shape(status):
        return "blocked"
    return "stop"


def restore_lease_for_resume(
    *,
    status: Mapping[str, Any] | None,
    lease_data: Mapping[str, Any] | None,
    stop_report_response: Mapping[str, Any] | None,
    project_root: Path,
    outcome_journal_dir: Path | None = None,
) -> bool:
    """在 Core 与 HostProcessExit 均绑定同一 Action 后恢复其宿主租约。"""

    if not should_resume_host(status, lease_data, outcome_journal_dir):
        raise HostRunLeaseError("HOST_CONTINUATION_NOT_VERIFIED")
    assert lease_data is not None
    lease = HostRunLease.from_dict(lease_data)
    response_continuation = (
        stop_report_response.get("continuation")
        if isinstance(stop_report_response, Mapping)
        else None
    )
    report_path_value = (
        stop_report_response.get("stop_report_path")
        if isinstance(stop_report_response, Mapping)
        else None
    )
    assert stop_report_response is not None
    if (
        not isinstance(report_path_value, str)
        or not report_path_value
        or Path(report_path_value).is_absolute()
        or stop_report_response.get("lease_cleared") is not True
    ):
        raise HostRunLeaseError("HOST_STOP_REPORT_IDENTITY_MISMATCH")
    root = project_root.resolve()
    report_path = (root / report_path_value).resolve()
    if root not in report_path.parents or not report_path.is_file():
        raise HostRunLeaseError("HOST_STOP_REPORT_IDENTITY_MISMATCH")
    stop_report = _read_mapping(report_path)
    continuation = stop_report.get("continuation") if isinstance(stop_report, Mapping) else None
    identity = continuation.get("action_identity") if isinstance(continuation, Mapping) else None
    observation = (
        stop_report.get("last_host_observation")
        if isinstance(stop_report, Mapping)
        else None
    )
    expected_identity = {
        "thread_id": lease.thread_id,
        "message_id": lease.action_message_id,
        "execution_generation": lease.execution_generation,
        "fencing_token": lease.fencing_token,
        "build_id": lease.build_id,
    }
    if (
        stop_report is None
        or stop_report.get("schema_version") != "1.0"
        or stop_report.get("termination_category") != "host_process_exited_with_continue"
        or stop_report.get("disposition") != "CONTINUE"
        or stop_report.get("lease_cleared") is not True
        or stop_report.get("host_session_id") != lease.host_session_id
        or stop_report.get("platform") != lease.platform
        or not isinstance(continuation, Mapping)
        or continuation.get("schema_version") != "1.0"
        or continuation.get("after_host_return") != "recheck_core_status"
        or continuation != response_continuation
        or identity != expected_identity
        or not isinstance(observation, Mapping)
        or observation.get("event") != "HostProcessExit"
    ):
        raise HostRunLeaseError("HOST_STOP_REPORT_IDENTITY_MISMATCH")
    return HostRunLeaseStore(project_root).restore_if_absent(lease)


def _has_core_status_shape(status: Mapping[str, Any] | None) -> bool:
    """拒绝把缺失或不完整的 Core 状态误当成正常停止。"""

    if status is None:
        return False
    thread_id = status.get("thread_id")
    next_operation = status.get("next_operation")
    if (
        isinstance(thread_id, str)
        and bool(thread_id)
        and isinstance(next_operation, Mapping)
        and next_operation.get("operation") == "terminal"
    ):
        return True
    current_stage = status.get("current_stage")
    expected_stage = status.get("expected_stage")
    tick = status.get("tick")
    return (
        isinstance(thread_id, str)
        and bool(thread_id)
        and isinstance(current_stage, str)
        and bool(current_stage)
        and isinstance(expected_stage, str)
        and bool(expected_stage)
        and isinstance(tick, int)
        and not isinstance(tick, bool)
        and tick >= 0
    )


def _repair_is_exhausted(journal_dir: Path, action_message_id: str) -> bool:
    """检查当前 Action 的宿主交接记录是否已进入不可修复终态。"""

    if not is_safe_action_message_id(action_message_id):
        return True
    try:
        resolved_journal_dir = journal_dir.resolve()
        journal_path = (resolved_journal_dir / f"{action_message_id}.json").resolve()
    except (OSError, RuntimeError):
        return True
    if resolved_journal_dir not in journal_path.parents:
        return True
    if not journal_path.is_file():
        return False
    record = _read_mapping(journal_path)
    if record is None or record.get("action_message_id") != action_message_id:
        return True
    # 宿主协议失败不是 Coordinator Result repair。它已经由 Core 映射为
    # HOST_PROTOCOL_RETRY_EXHAUSTED；即使外层进程退出顺序暂时保留
    # CONTINUE lease，也绝不能再次把同一坏 Action 交给宿主，形成反馈死循环。
    if record.get("status") == "protocol_failed":
        return True
    if record.get("failure_kind") == "protocol":
        return True
    result = record.get("result")
    if isinstance(result, Mapping) and result.get("spawn_error_code") == (
        "HOST_PROTOCOL_FAILURE"
    ):
        return True
    return record.get("status") in {"rejected", "assembly_rejected"} and (
        record.get("repairable") is not True
    )


def _read_mapping(path: Path) -> Mapping[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, Mapping) else None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status-file", type=Path, required=True)
    parser.add_argument("--lease-file", type=Path, required=True)
    parser.add_argument("--outcome-journal-dir", type=Path, required=True)
    parser.add_argument("--restore-lease-before-resume", action="store_true")
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("--stop-report-file", type=Path)
    args = parser.parse_args(argv)
    status = _read_mapping(args.status_file)
    lease_data = _read_mapping(args.lease_file)
    decision = continuation_decision(status, lease_data, args.outcome_journal_dir)
    if args.restore_lease_before_resume:
        if decision != "resume" or args.project_root is None or args.stop_report_file is None:
            print("HOST_CONTINUATION_NOT_VERIFIED", file=sys.stderr)
            return 75
        try:
            restore_lease_for_resume(
                status=status,
                lease_data=lease_data,
                stop_report_response=_read_mapping(args.stop_report_file),
                project_root=args.project_root,
                outcome_journal_dir=args.outcome_journal_dir,
            )
        except HostRunLeaseError as exc:
            print(str(exc), file=sys.stderr)
            return 75
    print(decision)
    return 0


__all__ = ["continuation_decision", "main", "restore_lease_for_resume", "should_resume_host"]


if __name__ == "__main__":
    raise SystemExit(main())
