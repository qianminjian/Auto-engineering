"""Worker 原生结果的唯一解析与业务 envelope 归一化边界。"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from auto_engineering.host.worker_evidence_contracts import (
    HostEvidenceValidationError,
)

_INLINE_CODE_SPAN = re.compile(r"(?<!`)`(?!`)[^`\n]*`(?!`)")


class _DuplicateJSONKeyError(ValueError):
    """JSON object containing a repeated key, which is ambiguous evidence."""


def _unique_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJSONKeyError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _reject_non_standard_json_number(value: str) -> None:
    raise ValueError(f"non-standard JSON numeric constant: {value}")


def load_native_worker_json(text: str) -> object:
    """Load standard JSON while rejecting duplicate keys at any depth."""

    return json.loads(
        text,
        object_pairs_hook=_unique_object_pairs,
        parse_constant=_reject_non_standard_json_number,
    )


def canonical_worker_business_status(value: object) -> str | None:
    """在 Worker 与 Host 的唯一交接边界归一化业务状态。"""

    if not isinstance(value, str):
        return None
    return {
        "complete": "completed",
        "success": "completed",
        "ok": "completed",
        "timeout": "timed_out",
    }.get(value, value)


def _strip_claude_result_annotation(text: str, *, status: str) -> str:
    """Remove only Claude's exact trailing, status-bound ``<result>`` metadata."""

    opening = "<result>"
    closing = "</result>"
    closing_start = text.rfind(closing)
    opening_start = text.rfind(opening, 0, closing_start) if closing_start >= 0 else -1
    if opening_start < 0 or text[closing_start + len(closing) :].strip():
        return text

    annotation_text = text[opening_start + len(opening) : closing_start].strip()
    try:
        annotation, end = json.JSONDecoder(
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_non_standard_json_number,
        ).raw_decode(annotation_text)
    except json.JSONDecodeError:
        return text
    except ValueError as exc:
        raise HostEvidenceValidationError(
            (f"WORKER_NATIVE_RESULT_INVALID:{exc}",)
        ) from exc
    if annotation_text[end:].strip():
        return text
    if (
        not isinstance(annotation, Mapping)
        or set(annotation) != {"status", "summary"}
        or canonical_worker_business_status(annotation.get("status")) != canonical_worker_business_status(status)
        or not isinstance(annotation.get("summary"), str)
        or not annotation["summary"].strip()
    ):
        return text

    business_text = text[:opening_start].rstrip()
    return business_text or text


def _json_object_candidates(text: str) -> list[Mapping[str, Any]]:
    """提取文本中的完整 JSON 对象，保留嵌套结构并拒绝歧义。"""

    decoder = json.JSONDecoder(
        object_pairs_hook=_unique_object_pairs,
        parse_constant=_reject_non_standard_json_number,
    )
    candidates: list[Mapping[str, Any]] = []
    cursor = 0
    inline_spans = tuple(_INLINE_CODE_SPAN.finditer(text))
    span_index = 0
    while cursor < len(text):
        start = text.find("{", cursor)
        if start < 0:
            break
        while span_index < len(inline_spans) and inline_spans[span_index].end() <= start:
            span_index += 1
        if span_index < len(inline_spans) and inline_spans[span_index].start() <= start:
            cursor = inline_spans[span_index].end()
            continue
        try:
            candidate, end = decoder.raw_decode(text, start)
        except _DuplicateJSONKeyError as exc:
            raise HostEvidenceValidationError(
                (f"WORKER_NATIVE_RESULT_INVALID:{exc}",)
            ) from exc
        except json.JSONDecodeError:
            cursor = start + 1
            continue
        except ValueError as exc:
            raise HostEvidenceValidationError(
                (f"WORKER_NATIVE_RESULT_INVALID:{exc}",)
            ) from exc
        if isinstance(candidate, Mapping):
            candidates.append(candidate)
        # raw_decode 已消费完整对象；跳过内部嵌套对象，使第二个顶层对象仍可见。
        cursor = end
    return candidates


def parse_native_worker_result(
    raw: object,
    *,
    worker_id: str,
    status: str,
) -> dict[str, Any]:
    """从原生 Agent 返回中提取唯一业务对象，不采纳宿主事实字段。

    Claude 的原生返回通常是 ``{"content": [{"type": "text", ...}]}``，
    Worker 可能在文本中使用 JSON fenced block。这里只接受一个对象；结果若
    已经是四字段 Worker artifact 则原样校验，否则把纯业务对象放入当前 Host
    已知的 Worker envelope。句柄、模型和隔离事实永远不从文本读取。
    """

    required = {"worker_id", "status", "payload", "summary"}
    envelope_identity = {"worker_id", "status", "payload"}
    host_fields = {
        "native_worker_handle",
        "actual_model",
        "isolation_evidence",
        "attestation",
        "worker_attestations",
        "receipt",
        "outcomes",
    }

    # Codex 原生 Worker 的结构化返回可能带单层 ``result`` envelope。
    if isinstance(raw, Mapping) and set(raw) == {"result"}:
        wrapped = raw["result"]
        if not isinstance(wrapped, Mapping):
            raise HostEvidenceValidationError((f"WORKER_NATIVE_RESULT_INVALID:{worker_id}",))
        raw = wrapped

    candidates: list[Mapping[str, Any]] = []
    if isinstance(raw, Mapping) and set(raw) == required:
        candidates = [raw]
    elif isinstance(raw, Mapping) and isinstance(raw.get("content"), list):
        content_blocks = raw["content"]
        assert isinstance(content_blocks, list)
        texts = [
            block["text"]
            for block in content_blocks
            if isinstance(block, Mapping) and block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        for text in texts:
            normalized_text = _strip_claude_result_annotation(text, status=status)
            candidates.extend(_json_object_candidates(normalized_text))
    elif isinstance(raw, list):
        texts = [
            block["text"]
            for block in raw
            if isinstance(block, Mapping) and block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        for text in texts:
            normalized_text = _strip_claude_result_annotation(text, status=status)
            candidates.extend(_json_object_candidates(normalized_text))
    elif isinstance(raw, Mapping):
        # 结构化业务 JSON 作为 payload；宿主 envelope 仍由当前调用绑定。
        candidates = [raw]
    if len(candidates) != 1:
        raise HostEvidenceValidationError((f"WORKER_NATIVE_RESULT_INVALID:{worker_id}",))

    candidate = candidates[0]
    if not candidate or set(candidate) == {"result"}:
        raise HostEvidenceValidationError((f"WORKER_NATIVE_RESULT_INVALID:{worker_id}",))
    if host_fields.intersection(candidate):
        raise HostEvidenceValidationError((f"WORKER_NATIVE_RESULT_HOST_FIELDS:{worker_id}",))
    artifact_like = required.intersection(candidate)
    if artifact_like:
        candidate_keys = set(candidate)
        if candidate_keys not in (required, envelope_identity):
            raise HostEvidenceValidationError((f"WORKER_NATIVE_RESULT_INVALID:{worker_id}",))
        if (
            candidate.get("worker_id") != worker_id
            or not isinstance(candidate.get("status"), str)
            or canonical_worker_business_status(candidate.get("status")) != canonical_worker_business_status(status)
            or not isinstance(candidate.get("payload"), dict)
            or (candidate_keys == required and not isinstance(candidate.get("summary"), str))
        ):
            raise HostEvidenceValidationError((f"WORKER_NATIVE_RESULT_INVALID:{worker_id}",))
        normalized = dict(candidate)
        # summary is audit metadata, not business output.
        normalized.setdefault("summary", "native_worker_result")
        return normalized

    return {
        "worker_id": worker_id,
        "status": status,
        "payload": dict(candidate),
        "summary": "native_worker_result",
    }


__all__ = [
    "canonical_worker_business_status",
    "load_native_worker_json",
    "parse_native_worker_result",
]
