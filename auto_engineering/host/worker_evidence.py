"""Worker 业务产物与宿主原生证据的边界原语。

本模块负责 Worker evidence 值对象和 Action 代际绑定；原生回包解析由
``worker_native_result_parser`` 单独持有。它不推进 Tick、不创建 Action，
也不负责最终 Result 组装；这些职责仍由
``HostExecutionAssembler`` 与 Core 持有。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from auto_engineering.host.recovery_contract import WORKER_PROTOCOL_ERROR_CODES
from auto_engineering.host.worker_artifact_parser import (
    parse_private_worker_artifact,
)
from auto_engineering.host.worker_evidence_contracts import (
    HostEvidenceValidationError,
    WorkerOutcomeCollectionError,
)
from auto_engineering.host.worker_evidence_io import (
    atomic_write_bytes as _atomic_write_bytes,
)
from auto_engineering.host.worker_evidence_io import (
    atomic_write_json as _atomic_write_json,
)
from auto_engineering.host.worker_evidence_io import (
    canonical_bytes as _canonical_bytes,
)
from auto_engineering.host.worker_execution_binding import (
    resolve_worker_execution_binding as _resolve_worker_execution_binding,
)
from auto_engineering.host.worker_native_result_parser import (
    canonical_worker_business_status as _canonical_worker_business_status,
)
from auto_engineering.host.worker_native_result_parser import (
    parse_native_worker_result as _native_business_artifact,
)


def _native_handle_is_missing(value: str | None) -> bool:
    """识别宿主显式传入的缺失句柄哨兵，避免误当成真实句柄。"""

    return not value or value == "unreported" or value.startswith("unreported:")


def _business_payload_reports_test_failure(payload: Mapping[str, Any]) -> bool:
    """判断业务产物是否明确报告了测试失败或测试错误。

    这是 Worker 业务产物进入宿主失败终结路径的唯一分类规则。只接受
    非布尔整数且大于零，避免把字符串、布尔值或缺失字段猜测成失败。
    """

    test_results = payload.get("test_results")
    if not isinstance(test_results, Mapping):
        return False
    return any(
        isinstance(value, int) and not isinstance(value, bool) and value > 0
        for key in ("failed", "errors")
        for value in (test_results.get(key),)
    )


@dataclass(frozen=True, slots=True)
class NativeWorkerOutcome:
    worker_id: str
    native_worker_handle: str
    status: str
    payload: dict[str, Any]
    summary: str
    actual_model: str
    isolation_evidence: str | None = None
    execution_generation: int | None = None
    fencing_token: str | None = None

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        if self.execution_generation is None:
            value.pop("execution_generation")
        if self.fencing_token is None:
            value.pop("fencing_token")
        return value


def can_replace_retryable_outcome(
    previous: NativeWorkerOutcome,
    current: NativeWorkerOutcome,
) -> bool:
    """判断同一 Action 的新回写是否可以替换旧的可重试事实。"""
    retryable_statuses = {
        "failed",
        "cancelled",
        "timeout",
        "timed_out",
        "errored",
    }
    same_generation_placeholder_repair = (
        previous.worker_id == current.worker_id
        and previous.native_worker_handle == current.native_worker_handle
        and previous.status == current.status
        and previous.payload == current.payload
        and previous.summary == current.summary
        and previous.execution_generation == current.execution_generation
        and previous.fencing_token == current.fencing_token
        and previous.isolation_evidence == current.isolation_evidence
        and previous.actual_model in {"unknown", "unreported"}
        and current.actual_model in {"unknown", "unreported"}
    )
    same_generation_protocol_repair = (
        previous.worker_id == current.worker_id
        and previous.native_worker_handle == current.native_worker_handle
        and previous.execution_generation == current.execution_generation
        and previous.fencing_token == current.fencing_token
        and previous.status in retryable_statuses
        and isinstance(previous.payload, Mapping)
        and previous.payload.get("error_code") in WORKER_PROTOCOL_ERROR_CODES
        and not (
            isinstance(previous.payload.get("detail"), str)
            and "WORKER_NATIVE_RESULT_CONFLICT:" in previous.payload["detail"]
        )
        and current.status == "completed"
    )
    return (
        same_generation_placeholder_repair
        or same_generation_protocol_repair
        or (
            previous.status in retryable_statuses
            and isinstance(previous.execution_generation, int)
            and not isinstance(previous.execution_generation, bool)
            and isinstance(current.execution_generation, int)
            and not isinstance(current.execution_generation, bool)
            and current.execution_generation > previous.execution_generation
        )
    )


def _outcomes_are_ready(
    *,
    action: Mapping[str, object],
    outcome_items: object,
    allowed_statuses: set[str],
) -> bool:
    """按同一值对象形状校验一组 Action-scoped Worker outcomes。"""
    if not isinstance(outcome_items, list):
        return False
    spawn = action.get("spawn")
    if not isinstance(spawn, Mapping):
        return False
    invocations = spawn.get("invocations")
    if not isinstance(invocations, list) or not invocations:
        return False
    expected_workers = {
        item.get("worker_id")
        for item in invocations
        if isinstance(item, Mapping) and isinstance(item.get("worker_id"), str)
    }
    if len(outcome_items) != len(expected_workers) or not expected_workers:
        return False
    host_execution = action.get("host_execution")
    raw_workers = host_execution.get("workers") if isinstance(host_execution, Mapping) else None
    templates = (
        {
            item.get("worker_id"): item
            for item in raw_workers
            if isinstance(item, Mapping) and isinstance(item.get("worker_id"), str)
        }
        if isinstance(raw_workers, list)
        else {}
    )
    parsed: dict[str, NativeWorkerOutcome] = {}
    for item in outcome_items:
        if not isinstance(item, Mapping):
            return False
        try:
            outcome = NativeWorkerOutcome(**dict(item))
        except (TypeError, ValueError):
            return False
        if (
            outcome.worker_id not in expected_workers
            or outcome.worker_id in parsed
            or outcome.status not in allowed_statuses
            or not isinstance(outcome.payload, dict)
            or not isinstance(outcome.summary, str)
            or not outcome.summary
            or not isinstance(outcome.actual_model, str)
            or not outcome.actual_model
            or _native_handle_is_missing(outcome.native_worker_handle)
            or not outcome.isolation_evidence
        ):
            return False
        try:
            expected_generation, expected_fence = _resolve_worker_execution_binding(
                action,
                templates.get(outcome.worker_id),
                outcome.worker_id,
            )
        except HostEvidenceValidationError:
            return False
        if outcome.execution_generation != expected_generation or outcome.fencing_token != expected_fence:
            return False
        parsed[outcome.worker_id] = outcome
    return set(parsed) == expected_workers


def native_outcomes_are_ready(
    *,
    action: Mapping[str, object],
    outcome_items: object,
) -> bool:
    """只把完整的 completed outcomes 视为可恢复。"""
    return _outcomes_are_ready(
        action=action,
        outcome_items=outcome_items,
        allowed_statuses={"completed"},
    )


def worker_failure_outcomes_are_ready(
    *,
    action: Mapping[str, object],
    outcome_items: object,
) -> bool:
    """判断共享 outcomes 是否已形成完整的 Worker 失败事实。"""

    return _outcomes_are_ready(
        action=action,
        outcome_items=outcome_items,
        allowed_statuses={"failed", "cancelled", "timeout", "timed_out", "errored"},
    )


__all__ = [
    "HostEvidenceValidationError",
    "NativeWorkerOutcome",
    "WorkerOutcomeCollectionError",
    "_atomic_write_bytes",
    "_atomic_write_json",
    "_business_payload_reports_test_failure",
    "_canonical_bytes",
    "_canonical_worker_business_status",
    "_native_business_artifact",
    "_native_handle_is_missing",
    "_resolve_worker_execution_binding",
    "native_outcomes_are_ready",
    "parse_private_worker_artifact",
    "worker_failure_outcomes_are_ready",
]
