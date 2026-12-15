"""一次 Worker Result 事务的规范化事实指纹。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from auto_engineering.host.spawn_contract import SpawnPlan
from auto_engineering.host.worker_evidence import (
    NativeWorkerOutcome,
    _canonical_bytes,
)


def assembly_rejection_fingerprint(
    action_message_id: str,
    *,
    coordinator_payload: Mapping[str, Any],
    error_code: str,
    violations: Sequence[str],
    outcomes: Sequence[Mapping[str, Any]] | None,
) -> str:
    """返回组装拒绝的确定性指纹。"""

    return hashlib.sha256(json.dumps(
        {
            "action_message_id": action_message_id,
            "coordinator_payload": dict(coordinator_payload),
            "error_code": error_code,
            "violations": list(violations),
            "outcomes": [dict(item) for item in outcomes]
            if outcomes is not None else None,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def outcomes_fingerprint(
    action_message_id: str,
    outcomes: Sequence[Mapping[str, Any]],
) -> str:
    """返回 Action 绑定 Worker outcomes 的确定性指纹。"""

    return hashlib.sha256(_canonical_bytes({
        "action_message_id": action_message_id,
        "outcomes": [dict(item) for item in outcomes],
    })).hexdigest()


def result_payloads_match(
    left: object,
    right: object,
) -> bool:
    """用 JSON 规范编码比较候选，保留 bool、int、float 等 JSON 类型差异。"""

    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        return False
    try:
        return _canonical_bytes(dict(left)) == _canonical_bytes(dict(right))
    except (TypeError, ValueError):
        return False


def core_protocol_failure_confirms_result(
    record: object,
    submitted_result: Mapping[str, Any],
    core_response: Mapping[str, Any],
) -> bool:
    """Core 的协议失败必须与同一 Action 的候选 Result 精确绑定。"""

    if not isinstance(record, Mapping):
        return False
    marker = record.get("core_error_code")
    return (
        record.get("status") == "protocol_failed"
        and record.get("failure_kind") == "protocol"
        and record.get("action_message_id") == submitted_result.get("causation_id")
        and (marker is None or marker == "HOST_PROTOCOL_RETRY_EXHAUSTED")
        and result_payloads_match(record.get("result"), submitted_result)
        and core_response.get("action") == "error"
        and core_response.get("error_code") == "HOST_PROTOCOL_RETRY_EXHAUSTED"
    )


def serialize_and_fingerprint_outcomes(
    *,
    action_message_id: str,
    outcome_by_worker: Mapping[str, NativeWorkerOutcome],
    plan: SpawnPlan,
    coordinator_payload: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], str, str]:
    """返回序列化 outcomes、事实指纹和包含 Coordinator 语义的 Result 指纹。"""

    serialized_outcomes = [
        outcome_by_worker[item.worker_id].to_dict() for item in plan.invocations
    ]
    outcomes_fingerprint = hashlib.sha256(
        _canonical_bytes({
            "action_message_id": action_message_id,
            "outcomes": serialized_outcomes,
        })
    ).hexdigest()
    fingerprint = hashlib.sha256(_canonical_bytes({
        "action_message_id": action_message_id,
        "outcomes": serialized_outcomes,
        "coordinator_payload": dict(coordinator_payload),
    })).hexdigest()
    return serialized_outcomes, outcomes_fingerprint, fingerprint


__all__ = [
    "assembly_rejection_fingerprint",
    "core_protocol_failure_confirms_result",
    "outcomes_fingerprint",
    "result_payloads_match",
    "serialize_and_fingerprint_outcomes",
]
