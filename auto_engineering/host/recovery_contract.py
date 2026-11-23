"""Host recovery operation names shared by every host projection."""

from __future__ import annotations

from collections.abc import Mapping

# These values are protocol data, not host-specific prose.  Keep one spelling so
# Claude Code, Codex and the public CLI cannot silently choose different repair
# branches for the same active Action.
WORKER_OUTCOMES_COMMITTED = "worker_outcomes_committed"
REPAIR_COORDINATOR_THEN_FINALIZE = "repair_coordinator_then_finalize"
NATIVE_OUTCOMES_READY = "native_outcomes_ready"
HOST_PROTOCOL_FAILURE = "HOST_PROTOCOL_FAILURE"
HOST_PROTOCOL_RETRY_EXHAUSTED = "HOST_PROTOCOL_RETRY_EXHAUSTED"
HOST_PROTOCOL_RECOVERY = "host_protocol_failure"
WORKER_PROTOCOL_ERROR_CODES = frozenset(
    {
        HOST_PROTOCOL_FAILURE,
        "HOST_WORKER_OUTPUT_INVALID",
        "HOST_WORKER_OUTPUT_MISSING",
        "HOST_WORKER_OUTPUT_STALE",
        "HOST_WORKER_ATTESTATION_MISSING",
    }
)
WORKER_RECOVERY_STATUSES = frozenset({
    NATIVE_OUTCOMES_READY,
    WORKER_OUTCOMES_COMMITTED,
    "worker_artifact_repair",
    "worker_attestation_pending",
    HOST_PROTOCOL_RECOVERY,
})


def is_worker_execution_action(action: object) -> bool:
    """判断宿主视图是否仍需按 Worker 证据链处理。

    恢复投影会移除 ``spawn`` 以禁止再次启动，但它仍然是同一 Worker
    Action 的记录/最终化视图，不能被误判成 inline Action。
    """

    if not isinstance(action, Mapping):
        return False
    if isinstance(action.get("spawn"), Mapping):
        return True
    host_execution = action.get("host_execution")
    recovery = (
        host_execution.get("recovery")
        if isinstance(host_execution, Mapping)
        else None
    )
    return (
        isinstance(recovery, Mapping)
        and recovery.get("status") in WORKER_RECOVERY_STATUSES
    )


def result_repair_instruction(existing_instruction: object) -> str:
    """保留具体修复要求，并补充 Result repair 的执行边界。"""

    contract = (
        "当前是 Result repair：只修复 Coordinator 业务产物；"
        "不得重新启动 Worker，必须复用 outcomes_ref 中的权威 Worker outcomes，"
        "完成后再调用 Finalizer、validate 和 submit。"
    )
    if isinstance(existing_instruction, str) and existing_instruction.strip():
        return f"{existing_instruction.rstrip()}\n\n{contract}"
    return contract

__all__ = [
    "HOST_PROTOCOL_FAILURE",
    "HOST_PROTOCOL_RECOVERY",
    "HOST_PROTOCOL_RETRY_EXHAUSTED",
    "NATIVE_OUTCOMES_READY",
    "REPAIR_COORDINATOR_THEN_FINALIZE",
    "WORKER_OUTCOMES_COMMITTED",
    "WORKER_PROTOCOL_ERROR_CODES",
    "WORKER_RECOVERY_STATUSES",
    "is_worker_execution_action",
    "result_repair_instruction",
]
