"""宿主原生输出中的 usage/cost 事实解析。

该模块只读取宿主已经产生的 ``stream-json`` 结果，不估算、不从自然语言
摘要猜测成本，也不把结果内容写回 Loop 状态。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auto_engineering.host.attempt_manifest import (
    AttemptManifestError,
    read_attempt_segments,
)


class HostUsageAttestationError(ValueError):
    """宿主 usage 回包缺失或不满足机器合同。"""


@dataclass(frozen=True, slots=True)
class HostUsageAttestation:
    """宿主输出中所有完整进程结果的 usage 事实。"""

    cost_usd: float
    input_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    output_tokens: int
    source: str = "claude-cli-result"


def _non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise HostUsageAttestationError(f"HOST_USAGE_FIELD_INVALID:{field}")
    return value


def _result_usage(payload: dict[str, Any]) -> HostUsageAttestation | None:
    cost = payload.get("total_cost_usd")
    usage = payload.get("usage")
    if (
        isinstance(cost, bool)
        or not isinstance(cost, (int, float))
        or not math.isfinite(cost)
        or cost < 0
    ):
        return None
    if not isinstance(usage, dict):
        return None
    required_fields = (
        "input_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "output_tokens",
    )
    if any(field not in usage for field in required_fields):
        return None
    return HostUsageAttestation(
        cost_usd=float(cost),
        input_tokens=_non_negative_int(usage.get("input_tokens"), "input_tokens"),
        cache_read_tokens=_non_negative_int(
            usage.get("cache_read_input_tokens"), "cache_read_input_tokens"
        ),
        cache_write_tokens=_non_negative_int(
            usage.get("cache_creation_input_tokens"),
            "cache_creation_input_tokens",
        ),
        output_tokens=_non_negative_int(usage.get("output_tokens"), "output_tokens"),
    )


def _result_usages(lines: list[str]) -> list[HostUsageAttestation]:
    results: list[HostUsageAttestation] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise HostUsageAttestationError("CLAUDE_COST_EVIDENCE_MISSING") from exc
        if not isinstance(payload, dict) or payload.get("type") != "result":
            continue
        candidate = _result_usage(payload)
        if candidate is None:
            raise HostUsageAttestationError("CLAUDE_COST_EVIDENCE_MISSING")
        results.append(candidate)
    return results


def read_claude_stream_usage(
    path: Path, *, attempt_manifest_path: Path | None = None,
) -> HostUsageAttestation:
    """累加 Claude ``--output-format stream-json`` 每次进程的结果 usage。

    ``ae-host-run --auto-resume`` 将各次进程输出追加至同一文件；任一 result
    缺少完整成本事实都不得跳过。非结果 JSON 事件可忽略，损坏的行必须拒绝。
    """

    if attempt_manifest_path is not None:
        try:
            segments = read_attempt_segments(path, attempt_manifest_path)
        except AttemptManifestError as exc:
            raise HostUsageAttestationError(str(exc)) from exc
        results = []
        for segment in segments:
            try:
                candidates = _result_usages(segment.decode("utf-8").splitlines())
            except UnicodeDecodeError as exc:
                raise HostUsageAttestationError("CLAUDE_COST_EVIDENCE_MISSING") from exc
            if len(candidates) != 1:
                code = (
                    "CLAUDE_ATTEMPT_RESULT_MISSING"
                    if not candidates else "CLAUDE_ATTEMPT_RESULT_MULTIPLE"
                )
                raise HostUsageAttestationError(code)
            results.extend(candidates)
    else:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            raise HostUsageAttestationError("CLAUDE_USAGE_ATTESTATION_UNREADABLE") from exc
        results = _result_usages(lines)
    if not results:
        raise HostUsageAttestationError("CLAUDE_COST_EVIDENCE_MISSING")
    return HostUsageAttestation(
        cost_usd=math.fsum(item.cost_usd for item in results),
        input_tokens=sum(item.input_tokens for item in results),
        cache_read_tokens=sum(item.cache_read_tokens for item in results),
        cache_write_tokens=sum(item.cache_write_tokens for item in results),
        output_tokens=sum(item.output_tokens for item in results),
    )


__all__ = [
    "HostUsageAttestation",
    "HostUsageAttestationError",
    "read_claude_stream_usage",
]
