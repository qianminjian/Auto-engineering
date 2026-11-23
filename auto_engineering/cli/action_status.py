"""当前 Action 的只读状态摘要。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from auto_engineering.host.host_run_lease import host_build_id_from_action


def status_action_summary(action: Mapping[str, Any]) -> dict[str, Any]:
    """投影当前 Action 的宿主所需字段，不泄漏 Canonical 私有 context。"""
    host_execution = action.get("host_execution")
    work_files = action.get("work_files")
    if not isinstance(work_files, Mapping) and isinstance(host_execution, Mapping):
        work_files = host_execution.get("work_files")
    summary: dict[str, Any] = {}
    for key in (
        "message_id", "correlation_id", "causation_id", "thread_id", "tick",
        "action", "stage", "current_gap_index", "total_gaps",
        "gap_review_contract", "gate", "current_gap", "expected_format",
        "active_action_message_id", "resource", "retry_stage", "reason_code",
        "message", "suggestion",
        "missing_capabilities", "setup_failure_streak",
        "last_setup_failure_code",
    ):
        value = action.get(key)
        if isinstance(value, Mapping):
            summary[key] = dict(value)
        elif value is not None:
            summary[key] = value
    execution_generation = action.get("execution_generation", 1)
    if (
        isinstance(execution_generation, int)
        and not isinstance(execution_generation, bool)
        and execution_generation >= 1
    ):
        summary["execution_generation"] = execution_generation
    if isinstance(work_files, Mapping):
        summary["work_files"] = dict(work_files)
    if isinstance(host_execution, Mapping):
        recovery = host_execution.get("recovery")
        resource_recovery = host_execution.get("resource_recovery")
        if isinstance(recovery, Mapping) or isinstance(resource_recovery, Mapping):
            recovery_keys = (
                "status", "spawn_permitted", "action_message_id",
                "execution_generation", "worker_ids", "owner_session_id",
                "required_operation",
            )
            host_summary: dict[str, Any] = {}
            if isinstance(recovery, Mapping):
                host_summary["recovery"] = {
                    key: recovery[key]
                    for key in recovery_keys
                    if key in recovery
                }
            if isinstance(resource_recovery, Mapping):
                resource_recovery_keys = (
                    "schema_version", "status", "reason_code",
                    "resume_operation", "recovery_result_type", "retry_mode", "spawn_permitted",
                    "forbidden_operations", "required_operation",
                )
                host_summary["resource_recovery"] = {
                    key: resource_recovery[key]
                    for key in resource_recovery_keys
                    if key in resource_recovery
                }
                if (
                    action.get("action") == "resource_wait"
                    and action.get("stage") == "project_setup"
                    and action.get("retry_stage") == "project_setup"
                    and action.get("reason_code")
                    == "PROJECT_SETUP_RETRY_EXHAUSTED"
                    and resource_recovery.get("status") == "WAIT_RESOURCE"
                    and resource_recovery.get("reason_code")
                    == "PROJECT_SETUP_RETRY_EXHAUSTED"
                    and resource_recovery.get("recovery_result_type")
                    == "project_setup_completed"
                    and resource_recovery.get("retry_mode")
                    == "revalidate_same_action"
                    and resource_recovery.get("spawn_permitted") is False
                    and resource_recovery.get("required_operation")
                    == "repair_environment_then_submit_setup_result"
                ):
                    operations = host_execution.get("operations")
                    operation_names = {"finalize", "validate", "submit"}
                    if (
                        isinstance(operations, Mapping)
                        and operation_names <= operations.keys()
                        and all(
                            isinstance(operations[name], Mapping)
                            and isinstance(operations[name].get("argv"), list)
                            and bool(operations[name]["argv"])
                            for name in operation_names
                        )
                    ):
                        host_summary["operations"] = dict(operations)
            summary["host_execution"] = host_summary
    extensions = action.get("extensions")
    ae = extensions.get("ae") if isinstance(extensions, Mapping) else None
    execution_control = (
        ae.get("execution_control") if isinstance(ae, Mapping) else None
    )
    if isinstance(execution_control, Mapping):
        summary["extensions"] = {
            "ae": {"execution_control": dict(execution_control)}
        }
    engine_build_id = host_build_id_from_action(action)
    if engine_build_id is not None:
        summary["runtime_identity"] = {"engine_build_id": engine_build_id}
    return summary


__all__ = ["status_action_summary"]
