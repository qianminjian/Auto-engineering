"""共享 Worker outcomes 文件的唯一当前协议。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class OutcomeFileError(ValueError):
    """共享 outcomes 文件不符合当前 object envelope。"""


def parse_outcomes_document(value: object) -> list[dict[str, Any]]:
    """只解析当前 ``{"outcomes": [...]}`` 共享文件，不接受旧数组旁路。"""

    if not isinstance(value, Mapping):
        raise OutcomeFileError("OUTCOMES_DOCUMENT_OBJECT_REQUIRED")
    if set(value) != {"outcomes"}:
        raise OutcomeFileError("OUTCOMES_DOCUMENT_FIELDS_INVALID")
    raw = value.get("outcomes")
    if not isinstance(raw, list):
        raise OutcomeFileError("OUTCOMES_DOCUMENT_OUTCOMES_REQUIRED")
    if any(not isinstance(item, Mapping) for item in raw):
        raise OutcomeFileError("OUTCOMES_DOCUMENT_ITEM_INVALID")
    return [dict(item) for item in raw]


def validate_native_outcomes(items: list[dict[str, Any]]) -> str | None:
    """验证共享 outcomes 是否已形成可恢复的 Worker 事实。"""

    from auto_engineering.host.worker_evidence import NativeWorkerOutcome

    try:
        [NativeWorkerOutcome(**item) for item in items]
    except (TypeError, ValueError) as exc:
        return f"Worker outcome 字段不完整或类型错误: {exc.__class__.__name__}"
    return None


def coordinator_result_recoverable(
    is_spawn_action: bool,
    coordinator_error: str | None,
    outcomes_error: str | None,
    items: list[dict[str, Any]] | None,
) -> bool:
    """Worker 结果有效而 Coordinator 交接缺失时允许仅修复 Coordinator。"""

    if not is_spawn_action or coordinator_error is None or outcomes_error is not None or not items:
        return False
    return validate_native_outcomes(items) is None


__all__ = [
    "OutcomeFileError",
    "coordinator_result_recoverable",
    "parse_outcomes_document",
    "validate_native_outcomes",
]
