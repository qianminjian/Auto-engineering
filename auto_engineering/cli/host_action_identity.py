"""宿主 Action 的平台恢复与执行代际绑定。"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

from auto_engineering.cli.host_resume_platform import resume_host_platform
from auto_engineering.cli.host_worker_artifact_paths import (
    existing_worker_generations,
    has_worker_generation_artifact,
)
from auto_engineering.cli.host_worker_ownership import (
    ExecutionOwnershipUncertainError,
    worker_has_recoverable_artifact,
    workers_without_terminal_observation,
)
from auto_engineering.host.outcome_journal import (
    OutcomeJournal,
    OutcomeJournalTransitionError,
)
from auto_engineering.host.path_contract import (
    worker_native_result_path,
    worker_outcome_path,
)
from auto_engineering.host.runtime_driver import host_build_id_from_action
from auto_engineering.host.worker_evidence import HostEvidenceValidationError


def _owner_termination_proven(
    stop_reports: object,
    *,
    action: Mapping[str, object],
    generation: int,
    current_session_id: str,
    expected_owner_session_id: str | None = None,
    expected_build_id: str | None = None,
    expected_platform: str | None = None,
) -> bool:
    thread_id = action.get("thread_id")
    message_id = action.get("message_id")
    build_id = expected_build_id or host_build_id_from_action(action)
    checker = getattr(stop_reports, "owner_termination_proven_for_action", None)
    if (
        not isinstance(thread_id, str)
        or not isinstance(message_id, str)
        or build_id is None
        or not callable(checker)
    ):
        return False
    return bool(checker(
        thread_id=thread_id,
        action_message_id=message_id,
        execution_generation=generation,
        current_session_id=current_session_id,
        expected_build_id=build_id,
        expected_owner_session_id=expected_owner_session_id,
        expected_platform=expected_platform,
    ))


def _artifact_checker_for_generation(
    action: Mapping[str, object], root: Path, generation: int
) -> Callable[[str], bool]:
    def check(worker_id: str) -> bool:
        return worker_has_recoverable_artifact(
            action,
            root,
            worker_id,
            generation,
            artifact_checker=_has_recoverable_worker_artifact,
        )

    return check


def _has_worker_generation_artifact(
    action: Mapping[str, object], root: Path, generation: int
) -> bool:
    """保留私有调用点；检查逻辑唯一归属 artifact path 模块。"""

    return has_worker_generation_artifact(action, root, generation)


def bind_worker_execution_identity(
    action: dict,
    root: Path,
    *,
    include_failure_journal: bool = True,
) -> dict:
    """为当前宿主会话绑定 Action generation；普通重读保持幂等。"""

    if not isinstance(action.get("spawn"), Mapping):
        return action
    message_id = action.get("message_id")
    thread_id = action.get("thread_id")
    if (
        not isinstance(message_id, str)
        or not message_id
        or not isinstance(thread_id, str)
        or not thread_id
    ):
        return action
    from auto_engineering.host import HostPlatform, detect_host
    from auto_engineering.host.runtime_driver import (
        HostRunLeaseStore,
        fencing_token_for,
        host_build_id_from_action,
        host_session_id_from_environ,
    )
    from auto_engineering.host.stop_report import HostStopReportStore

    detection = detect_host()
    if detection.platform is HostPlatform.UNKNOWN:
        return action
    session_id = host_session_id_from_environ(detection.platform)
    if not session_id:
        return action
    previous = HostRunLeaseStore(root).load()
    stop_reports = HostStopReportStore(root)
    try:
        failure_journal = OutcomeJournal(root).path_for(message_id)
    except OutcomeJournalTransitionError as exc:
        raise HostEvidenceValidationError(
            ("ACTION_IDENTITY_INVALID",)
        ) from exc
    try:
        journal = json.loads(failure_journal.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        journal = None
    has_failure_journal = (
        include_failure_journal
        and isinstance(journal, Mapping)
        and journal.get("status") in {"worker_failed", "protocol_failed"}
    )
    recovered_generation: int | None = None
    if previous is not None and previous.action_message_id == message_id:
        generation = previous.execution_generation
        if (
            previous.host_session_id != session_id
            or previous.platform != detection.platform.value
            or previous.thread_id != thread_id
            or previous.build_id != host_build_id_from_action(action)
        ):
            if not _owner_termination_proven(
                stop_reports,
                action=action,
                generation=generation,
                current_session_id=session_id,
                expected_owner_session_id=previous.host_session_id,
                expected_build_id=previous.build_id,
                expected_platform=previous.platform,
            ):
                raise ExecutionOwnershipUncertainError(
                    [],
                    generation,
                    owner_session_id=previous.host_session_id,
                    owner_uncertain=True,
                )
            # 跨会话只能复用 canonical parser 已确认的 native 事实。仅凭
            # 文件存在不能恢复旧代：半写入、空对象或自然语言回包都可能
            # 占住旧路径，随后让新的宿主在同一 generation 无限重复失败。
            # 同会话则保留当前代，由唯一 record 边界完成原地 repair。
            for candidate in range(previous.execution_generation, 0, -1):
                if _has_recoverable_worker_artifact(action, root, candidate):
                    uncertain_workers = workers_without_terminal_observation(
                        action,
                        root,
                        candidate,
                        recoverable_artifact_for_worker=(
                            _artifact_checker_for_generation(
                                action, root, candidate
                            )
                        ),
                    )
                    if uncertain_workers:
                        raise ExecutionOwnershipUncertainError(
                            uncertain_workers, candidate
                        )
                    recovered_generation = candidate
                    generation = candidate
                    break
            if recovered_generation is None:
                uncertain_workers = workers_without_terminal_observation(
                    action, root, previous.execution_generation
                )
                if uncertain_workers:
                    raise ExecutionOwnershipUncertainError(
                        uncertain_workers, previous.execution_generation
                    )
                generation = previous.execution_generation + 1
    else:
        existing_generations = existing_worker_generations(action, root)
        reported_generation = stop_reports.latest_generation_for_action(
            thread_id=thread_id,
            action_message_id=message_id,
        )
        latest_generation = max(
            max(existing_generations, default=0), reported_generation or 0
        )
        if latest_generation:
            if not _owner_termination_proven(
                stop_reports,
                action=action,
                generation=latest_generation,
                current_session_id=session_id,
                expected_platform=detection.platform.value,
            ):
                raise ExecutionOwnershipUncertainError(
                    [], latest_generation, owner_uncertain=True
                )
            # Stop Report 清理 lease 后，不能无条件回到 generation 1。
            # 只有最新代的 native 或私有业务 artifact 能被唯一边界接受时
            # 才复用；否则递增到新路径，保留旧证据并避免重复消费半成品。
            has_recoverable_artifact = _has_recoverable_worker_artifact(
                action, root, latest_generation
            )
            uncertain_workers = workers_without_terminal_observation(
                action,
                root,
                latest_generation,
                recoverable_artifact_for_worker=(
                    lambda worker_id: worker_has_recoverable_artifact(
                        action,
                        root,
                        worker_id,
                        latest_generation,
                        artifact_checker=_has_recoverable_worker_artifact,
                    )
                    if has_recoverable_artifact
                    else False
                ),
            )
            if uncertain_workers:
                raise ExecutionOwnershipUncertainError(
                    uncertain_workers, latest_generation
                )
            generation = (
                latest_generation
                if has_recoverable_artifact
                else latest_generation + 1
            )
        else:
            generation = 1
    if (
        has_failure_journal
        and recovered_generation is None
    ):
        failure_attempt = journal.get("failure_attempt")
        has_protocol_recovery_artifact = (
            journal.get("status") == "protocol_failed"
            and _has_recoverable_worker_artifact(action, root, generation)
        )
        if (
            isinstance(failure_attempt, int)
            and not isinstance(failure_attempt, bool)
            and not has_protocol_recovery_artifact
        ):
            generation = max(generation, failure_attempt + 1)
    bound = dict(action)
    bound["execution_generation"] = generation
    bound["fencing_token"] = fencing_token_for(message_id, session_id, generation)
    spawn = action.get("spawn")
    if isinstance(spawn, Mapping) and isinstance(spawn.get("invocations"), list):
        bound_spawn = dict(spawn)
        bound_spawn["invocations"] = [
            {
                **invocation,
                "outcome_path": worker_outcome_path(
                    message_id,
                    invocation["worker_id"],
                    generation,
                ),
            }
            if isinstance(invocation, Mapping)
            and isinstance(invocation.get("worker_id"), str)
            else invocation
            for invocation in spawn["invocations"]
        ]
        bound["spawn"] = bound_spawn
    return bound


def _has_valid_native_result_artifact(
    action: Mapping[str, object], root: Path, generation: int
) -> bool:
    """只有能被唯一 native 解析器接受的结果才可复用旧代。"""

    if generation < 1:
        return False
    message_id = action.get("message_id")
    spawn = action.get("spawn")
    invocations = spawn.get("invocations") if isinstance(spawn, Mapping) else None
    if not isinstance(message_id, str) or not message_id or not isinstance(invocations, list):
        return False
    from auto_engineering.host.worker_evidence import _native_business_artifact
    from auto_engineering.host.worker_native_result_parser import (
        load_native_worker_json,
    )

    root = root.resolve()
    for invocation in invocations:
        if not isinstance(invocation, Mapping):
            continue
        worker_id = invocation.get("worker_id")
        if not isinstance(worker_id, str) or not worker_id:
            continue
        native_path = (root / worker_native_result_path(
            message_id, worker_id, generation
        )).resolve()
        if root not in native_path.parents or not native_path.is_file():
            continue
        try:
            native_value = load_native_worker_json(
                native_path.read_text(encoding="utf-8")
            )
            native_status = (
                native_value.get("status")
                if isinstance(native_value, Mapping)
                else None
            )
            _native_business_artifact(
                native_value,
                worker_id=worker_id,
                status=native_status if isinstance(native_status, str) else "completed",
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            continue
        return True
    return False


def _has_valid_private_outcome_artifact(
    action: Mapping[str, object], root: Path, generation: int
) -> bool:
    """判断跨会话是否已有可继续 attestation 的私有业务 outcome。"""

    if generation < 1:
        return False
    message_id = action.get("message_id")
    spawn = action.get("spawn")
    invocations = spawn.get("invocations") if isinstance(spawn, Mapping) else None
    if not isinstance(message_id, str) or not message_id or not isinstance(invocations, list):
        return False
    root = root.resolve()
    from auto_engineering.host.worker_evidence import parse_private_worker_artifact

    for invocation in invocations:
        if not isinstance(invocation, Mapping):
            continue
        worker_id = invocation.get("worker_id")
        if not isinstance(worker_id, str) or not worker_id:
            continue
        outcome_path = (root / worker_outcome_path(
            message_id, worker_id, generation
        )).resolve()
        if root not in outcome_path.parents or not outcome_path.is_file():
            continue
        try:
            raw = json.loads(outcome_path.read_text(encoding="utf-8"))
            expected_format = action.get("expected_format")
            parse_private_worker_artifact(
                raw,
                worker_id=worker_id,
                status="completed",
                expected_format=(
                    expected_format if isinstance(expected_format, Mapping) else None
                ),
            )
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValueError,
        ):
            continue
        return True
    return False


def _has_recoverable_worker_artifact(
    action: Mapping[str, object], root: Path, generation: int
) -> bool:
    """返回可在新宿主中继续绑定的唯一 Worker artifact 判断。"""

    return _has_valid_native_result_artifact(action, root, generation) or (
        _has_valid_private_outcome_artifact(action, root, generation)
    )


__all__ = [
    "ExecutionOwnershipUncertainError",
    "bind_worker_execution_identity",
    "resume_host_platform",
]
