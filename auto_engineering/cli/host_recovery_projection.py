"""宿主 Worker 交接分类到 Action 恢复视图的唯一投影边界。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from auto_engineering.host.recovery_contract import HOST_PROTOCOL_RECOVERY


def project_host_attestation_repair_action(
    mapped_action: Mapping[str, Any],
    *,
    worker_id: str,
    worker_ids: tuple[str, ...] = (),
    detail: str,
    repair_kind: str = "attestation",
    missing_fields: tuple[str, ...] = (),
    artifact_refs: tuple[tuple[str, str, str | None], ...] = (),
    native_result_rejection: str | None = None,
    project_result_repair_action_fn: Callable,
) -> dict[str, Any]:
    """把唯一 Worker 交接分类投影成禁止重复 spawn 的宿主 Action。"""

    valid_kinds = {"attestation", "worker_artifact", "protocol_failure"}
    invalid_kind = repair_kind not in valid_kinds
    effective_kind = "protocol_failure" if invalid_kind else repair_kind
    effective_detail = (
        f"recovery_kind_invalid:{repair_kind}"
        if invalid_kind
        else detail
    )
    is_artifact_repair = effective_kind == "worker_artifact"
    is_protocol_failure = effective_kind == "protocol_failure"
    recovery_worker_ids = tuple(dict.fromkeys((worker_id, *worker_ids)))
    projected = (
        dict(mapped_action)
        if is_protocol_failure
        else project_result_repair_action_fn(
            mapped_action,
            {
                "error_code": (
                    "HOST_WORKER_ARTIFACT_REPAIRABLE"
                    if is_artifact_repair
                    else "HOST_WORKER_ATTESTATION_MISSING"
                ),
                "message": (
                    "Worker 私有产物格式无效，但同一 Action 的绑定原生结果可修复。"
                    if is_artifact_repair
                    else "Worker 业务产物已存在，但宿主原生事实尚未回写。"
                ),
                "violations": [f"{worker_id}:{effective_detail}"],
            },
        )
    )
    host_execution = projected.get("host_execution")
    host = dict(host_execution) if isinstance(host_execution, Mapping) else {}
    work_files = host.get("work_files")
    spawn = mapped_action.get("spawn")
    recovery: dict[str, Any] = {
        "schema_version": "1.0",
        "status": (
            HOST_PROTOCOL_RECOVERY
            if is_protocol_failure
            else "worker_artifact_repair"
            if is_artifact_repair
            else "worker_attestation_pending"
        ),
        "spawn_permitted": False,
        "forbidden_operations": ["spawn_worker"],
        "required_operation": (
            "record_worker_protocol_failure_then_finalize"
            if is_protocol_failure
            else "repair_worker_artifact_then_finalize"
            if is_artifact_repair
            else "record_worker_outcome_then_finalize"
        ),
        "worker_id": worker_id,
        "worker_ids": list(recovery_worker_ids),
        "detail": effective_detail,
        "repair_kind": effective_kind,
    }
    if is_protocol_failure:
        recovery["error_code"] = "HOST_PROTOCOL_FAILURE"
    if is_artifact_repair or is_protocol_failure:
        workers = host.get("workers")
        generation = next(
            (
                item.get("execution_generation")
                for item in workers
                if isinstance(item, Mapping) and item.get("worker_id") == worker_id
            ),
            None,
        ) if isinstance(workers, list) else None
        diagnostics = {
            "action_message_id": mapped_action.get("message_id"),
            "execution_generation": generation,
            "missing_fields": list(missing_fields),
            "source_artifact_types": ["private_worker_artifact", "bound_native_result"],
            "artifacts": [
                {"source": source, "path": path, "sha256": sha256}
                for source, path, sha256 in artifact_refs
            ],
            "recovery_decision": (
                "repair_from_bound_native_result"
                if is_artifact_repair
                else "retain_evidence_no_verified_native_repair"
            ),
        }
        if is_protocol_failure:
            diagnostics["native_result_rejection"] = native_result_rejection
        recovery["diagnostics"] = diagnostics
    if isinstance(spawn, Mapping):
        recovery["record_plan"] = {
            key: (
                [dict(item) for item in value]
                if key == "invocations" and isinstance(value, list)
                else value
            )
            for key, value in spawn.items()
        }
    if isinstance(work_files, Mapping):
        for key in ("outcomes", "coordinator_result", "result"):
            value = work_files.get(key)
            if isinstance(value, str) and value:
                recovery[f"{key}_ref"] = value
    host["recovery"] = recovery
    projected["host_execution"] = host
    projected.pop("spawn", None)
    projected["instruction"] = (
        (
            "当前 Worker 私有/native 交接无法证明业务结果，属于宿主协议失败。"
            "禁止重新启动 Worker，也不得消费 Worker 业务失败预算；保留原始证据，"
            "按固定 record_worker_outcome 合同记录 HOST_PROTOCOL_FAILURE，"
            "随后按当前 Action 的 finalize、validate、submit 顺序继续。"
        )
        if is_protocol_failure
        else (
            "当前 Worker 私有业务 outcome 格式无效，但同一 Action 的绑定原生结果有效。"
            "禁止重新启动 Worker；对 recovery.worker_ids 中每个 Worker，使用其同一"
            "Action 绑定原生结果按固定 record_worker_outcome 合同重建 canonical business envelope。"
            "宿主会隔离对应原私有文件并保持幂等，"
            "随后按当前 Action 的 finalize、validate、submit 顺序继续。"
        )
        if is_artifact_repair
        else (
            "当前 Worker 已写入私有业务 outcome，但宿主事实回写缺失。"
            "禁止重新启动或等待新的 Worker；对 recovery.worker_ids 中每个 Worker，"
            "使用其仍然有效的原生 Worker 返回值，按 host_execution.workers[]."
            "record_worker_outcome 固定模板补交 handle、actual_model 和实际 isolation_evidence，"
            "随后按当前 Action 的 finalize、"
            "validate、submit 顺序继续。若宿主已丢失原生 handle，必须保留该错误并停止，"
            "不得用 unreported 句柄伪造 completed。"
        )
    )
    return projected


__all__ = ["project_host_attestation_repair_action"]
