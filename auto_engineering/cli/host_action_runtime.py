"""CLI 宿主 Action 运行时投影的 canonical service。

这里承载 generation/fencing、Worker outcome 恢复和宿主 lease 绑定。
dev_loop.py 只保留协议入口与薄委托，不复制这套运行时决策。
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from auto_engineering.cli.host_action_identity import (
    bind_worker_execution_identity,
    resume_host_platform,  # noqa: F401
)
from auto_engineering.cli.host_action_lease_recovery import (
    should_preserve_active_continue_lease,
)
from auto_engineering.cli.host_action_work_files import (
    ensure_action_work_file_parents,
    root_bound_path,
)
from auto_engineering.cli.host_worker_ownership import (
    ExecutionOwnershipUncertainError,
    execution_ownership_wait_action,
)
from auto_engineering.host.outcome_file import (
    OutcomeFileError,
    parse_outcomes_document,
)
from auto_engineering.host.recovery_contract import (
    NATIVE_OUTCOMES_READY,
    REPAIR_COORDINATOR_THEN_FINALIZE,
    WORKER_OUTCOMES_COMMITTED,
)
from auto_engineering.host.worker_artifact_inspector import (
    classify_private_worker_artifacts,
)
from auto_engineering.host.worker_evidence import native_outcomes_are_ready


@contextmanager
def resume_platform_scope(platform: str | None) -> Iterator[None]:
    """把恢复平台作为一次 CLI 操作的显式边界传入宿主映射。"""

    if platform is None:
        yield
        return
    previous = os.environ.get("AE_HOST_PLATFORM")
    os.environ["AE_HOST_PLATFORM"] = platform
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("AE_HOST_PLATFORM", None)
        else:
            os.environ["AE_HOST_PLATFORM"] = previous


def map_action_for_host(action: dict) -> dict:
    """已识别宿主必须经过 Adapter 2.0 能力映射；未知 shell 保持核心协议。"""
    from auto_engineering.host import HostPlatform, detect_host
    from auto_engineering.loop.execution_control import project_execution_control

    # Canonical Action 保持不可变；宿主投影仍需修复完整 Gate 分类落地前生成的旧快照，
    # 否则旧人工 Gate 会被误判为 CONTINUE 并送入执行请求编译。
    action = project_execution_control(action)

    if not isinstance(action.get("message_id"), str):
        return action
    detection = detect_host()
    if detection.platform is HostPlatform.UNKNOWN:
        return action
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(detection.platform)
    profile = adapter.probe(
        detected=detection.capabilities,
        authorized=detection.capabilities,
    )
    return adapter.map_action(action, profile=profile).payload


def prepare_action_for_host(
    action: dict,
    root: Path,
    *,
    compact_view: bool | None = None,
    include_failure_journal: bool = True,
    bind_worker_execution_identity_fn: Callable = bind_worker_execution_identity,
    map_action_fn: Callable = map_action_for_host,
    project_host_attestation_repair_action: Callable,
    compact_action: Callable,
) -> dict:
    """映射 Action，并为当前原生宿主会话原子记录执行义务。"""

    try:
        action = bind_worker_execution_identity_fn(
            action,
            root,
            include_failure_journal=include_failure_journal,
        )
    except ExecutionOwnershipUncertainError as exc:
        waiting = execution_ownership_wait_action(action, exc)
        use_compact = (
            os.environ.get("AE_HOST_ACTION_VIEW", "").strip().lower() == "compact"
            if compact_view is None
            else compact_view
        )
        return compact_action(waiting, root) if use_compact else waiting
    except ValueError as exc:
        if not str(exc).startswith((
            "HOST_STOP_REPORT_",
            "HOST_WORKER_MANIFEST_INVALID:",
        )):
            raise
        import click

        raise click.ClickException(str(exc)) from exc
    mapped = map_action_fn(action)
    ensure_action_work_file_parents(mapped, root)
    host_execution = mapped.get("host_execution")
    if isinstance(action.get("spawn"), Mapping) and isinstance(
        host_execution, dict
    ):
        from auto_engineering.host.execution_assembler import (
            HostEvidenceValidationError,
            HostExecutionAssembler,
        )

        work_files = host_execution.get("work_files")
        result_ref = (
            work_files.get("result")
            if isinstance(work_files, Mapping)
            else None
        )
        outcomes_ref = (
            work_files.get("outcomes")
            if isinstance(work_files, Mapping)
            else None
        )
        coordinator_ref = (
            work_files.get("coordinator_result")
            if isinstance(work_files, Mapping)
            else None
        )
        if all(
            isinstance(value, str) and value
            for value in (result_ref, outcomes_ref, coordinator_ref)
        ):
            raw_workers = host_execution.get("workers")
            rejection = action.get("result_rejection")
            is_result_repair = (
                isinstance(rejection, Mapping)
                and rejection.get("repair_required") is True
            )
            semantic_context_refs = [
                str(worker["prompt_ref"])
                for worker in raw_workers
                if isinstance(worker, Mapping)
                and isinstance(worker.get("prompt_ref"), str)
            ] if isinstance(raw_workers, list) else []
            try:
                committed = HostExecutionAssembler(root).restore_committed_result_to_file(
                    action=action,
                    result_path=Path(str(result_ref)),
                    outcomes_path=Path(str(outcomes_ref)),
                )
            except HostEvidenceValidationError as exc:
                import click

                raise click.ClickException(str(exc)) from exc
            if committed is not None:
                # Core Action 快照保持不变；宿主投影只暴露唯一合法恢复动作。
                mapped.pop("spawn", None)
                host_execution.pop("workers", None)
                host_execution.pop("native_worker_tools", None)
                host_execution["recovery"] = {
                    "schema_version": "1.0",
                    "status": WORKER_OUTCOMES_COMMITTED,
                    "spawn_permitted": False,
                    "forbidden_operations": [
                        "spawn_worker",
                        "record_worker_outcome",
                    ],
                    "required_operation": REPAIR_COORDINATOR_THEN_FINALIZE,
                    "result_ref": result_ref,
                    "outcomes_ref": outcomes_ref,
                    "coordinator_result_ref": coordinator_ref,
                    "semantic_context_refs": semantic_context_refs,
                }
                mapped["instruction"] = (
                    "当前 Action 已有 Core 绑定的 Worker outcomes。"
                    "禁止启动 Worker；先验证并提交已固化 Result。"
                    "若业务预检失败，只修复 coordinator payload，"
                    "并使用已恢复 outcomes 重新 finalize。"
                )
            else:
                # Worker 已完成、原生事实已落盘，但进程可能在 Finalizer 提交前
                # 中断。此时重新 spawn 会重复付费且改变事实；只投影 finalize 恢复。
                import json

                outcomes_path = root_bound_path(Path(str(outcomes_ref)), root)
                coordinator_path = root_bound_path(
                    Path(str(coordinator_ref)), root
                )
                native_ready = False
                coordinator_ready = False
                try:
                    raw_outcomes = json.loads(
                        outcomes_path.read_text(encoding="utf-8")
                    )
                    try:
                        raw_coordinator = json.loads(
                            coordinator_path.read_text(encoding="utf-8")
                        )
                    except (OSError, json.JSONDecodeError):
                        raw_coordinator = None
                    coordinator_ready = isinstance(raw_coordinator, dict)
                    outcome_items = parse_outcomes_document(raw_outcomes)
                    native_ready = native_outcomes_are_ready(
                        action=mapped,
                        outcome_items=outcome_items,
                    )
                except (
                    KeyError,
                    OSError,
                    json.JSONDecodeError,
                    TypeError,
                    OutcomeFileError,
                ):
                    native_ready = False
                if native_ready:
                    mapped.pop("spawn", None)
                    host_execution.pop("workers", None)
                    host_execution.pop("native_worker_tools", None)
                    host_execution["recovery"] = {
                        "schema_version": "1.0",
                        "status": (
                            WORKER_OUTCOMES_COMMITTED
                            if is_result_repair
                            else NATIVE_OUTCOMES_READY
                        ),
                        "spawn_permitted": False,
                        "forbidden_operations": (
                            ["spawn_worker", "record_worker_outcome"]
                            if is_result_repair
                            else ["spawn_worker"]
                        ),
                        "required_operation": (
                            REPAIR_COORDINATOR_THEN_FINALIZE
                            if is_result_repair
                            else (
                                "finalize_current_native_outcomes"
                                if coordinator_ready
                                else "produce_coordinator_then_finalize"
                            )
                        ),
                        "coordinator_result_ready": coordinator_ready,
                        "result_ref": result_ref,
                        "outcomes_ref": outcomes_ref,
                        "coordinator_result_ref": coordinator_ref,
                        "semantic_context_refs": semantic_context_refs,
                    }
                    mapped["instruction"] = (
                        "当前 Action 的 Worker outcomes 已提交，但上一份 Coordinator "
                        "Result 未通过 Core 校验。禁止重新启动 Worker；只修复 Coordinator "
                        "payload；不得再次调用 record-worker-outcome，再调用 Finalizer、"
                        "validate 和 tick。"
                        if is_result_repair
                        else (
                            "当前 Action 的原生 Worker outcomes 与 Coordinator payload "
                            "已经完整落盘但尚未提交。"
                            "禁止重新启动 Worker；立即使用当前 outcomes 和 "
                            "coordinator_result 调用 Finalizer，再 validate/tick。"
                            if coordinator_ready
                            else
                            "当前 Action 的原生 Worker outcomes 已完整落盘，但宿主进程在 "
                            "Coordinator payload 写入前中断。禁止重新启动 Worker；先根据 "
                            "outcomes_ref 生成当前 Coordinator payload，再调用 Finalizer、"
                            "validate 和 tick。"
                        )
                    )
                elif not native_ready:
                    # 宿主进程可能在 Worker 写入私有业务 outcome、但尚未
                    # 回写原生事实时退出。跨进程恢复必须识别这个中间态，
                    # 否则 canonical Action 仍含 spawn 就会重复启动 Worker。
                    if isinstance(mapped.get("spawn"), Mapping):
                        classification = classify_private_worker_artifacts(
                            project_root=root,
                            action=mapped,
                        )
                        if classification.code in {
                            "HOST_WORKER_ATTESTATION_MISSING",
                            "HOST_WORKER_ARTIFACT_REPAIRABLE",
                            "HOST_PROTOCOL_FAILURE",
                        }:
                            mapped = project_host_attestation_repair_action(
                                mapped,
                                worker_id=classification.worker_id,
                                detail=(
                                    classification.detail
                                    or "private_business_artifact_only"
                                ),
                                repair_kind=(
                                    "worker_artifact"
                                    if classification.code
                                    == "HOST_WORKER_ARTIFACT_REPAIRABLE"
                                    else (
                                        "protocol_failure"
                                        if classification.code == "HOST_PROTOCOL_FAILURE"
                                        else "attestation"
                                    )
                                ),
                                missing_fields=classification.missing_fields,
                                artifact_refs=classification.artifact_refs,
                                native_result_rejection=(
                                    classification.native_result_rejection
                                ),
                            )
    from auto_engineering.host import HostPlatform, detect_host
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseError,
        HostRunLeaseStore,
        host_session_id_from_environ,
    )

    detection = detect_host()
    session_id = host_session_id_from_environ(
        detection.platform, project_root=root,
    )
    extensions = mapped.get("extensions")
    ae = extensions.get("ae") if isinstance(extensions, Mapping) else None
    control = ae.get("execution_control") if isinstance(ae, Mapping) else None
    requires_continuous_lease = (
        isinstance(control, Mapping)
        and control.get("disposition") == "CONTINUE"
    )
    requires_terminal_lease = (
        isinstance(control, Mapping)
        and control.get("disposition") == "TERMINAL"
    )
    requires_resource_lease = (
        isinstance(control, Mapping)
        and control.get("disposition") == "WAIT_RESOURCE"
    )
    if (
        detection.platform is not HostPlatform.UNKNOWN
        and session_id is None
        and requires_continuous_lease
        and isinstance(mapped.get("message_id"), str)
    ):
        raise HostRunLeaseError("HOST_SESSION_ID_UNAVAILABLE")
    if (
        detection.platform is not HostPlatform.UNKNOWN
        and session_id is not None
        and (
            requires_continuous_lease
            or requires_terminal_lease
            or requires_resource_lease
        )
        and isinstance(mapped.get("message_id"), str)
    ):
        lease = HostRunLease.from_action(
            mapped,
            platform=detection.platform.value,
            host_session_id=session_id,
        )
        HostRunLeaseStore(root).save(lease)
    elif (
        detection.platform is not HostPlatform.UNKNOWN
        and session_id is not None
        and isinstance(mapped.get("message_id"), str)
    ):
        # WAIT_USER/ERROR/HANDOFF 通常允许宿主让出控制权；但错误投影可能仍绑定
        # EventStore 中的同一 CONTINUE Action，所以清理前必须核验权威状态。
        # WAIT_RESOURCE 保留自己的租约，供外层退出边界记录 owner 终止证明。
        lease_store = HostRunLeaseStore(root)
        previous_lease = lease_store.load()
        preserve_active_continue_lease = should_preserve_active_continue_lease(
            mapped,
            root,
            previous_lease,
            session_id=session_id,
            platform=detection.platform.value,
        )
        if not preserve_active_continue_lease and (
            previous_lease is None or previous_lease.host_session_id == session_id
        ):
            lease_store.clear()
    use_compact = (
        os.environ.get("AE_HOST_ACTION_VIEW", "").strip().lower() == "compact"
        if compact_view is None
        else compact_view
    )
    return compact_action(mapped, root) if use_compact else mapped
