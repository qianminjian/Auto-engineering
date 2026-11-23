"""宿主 transcript 用量的统一 context 记录格式。"""

from __future__ import annotations

from typing import Any


def host_context_usage(
    *,
    context_id: str,
    values: tuple[int, int, int, int],
    model: str,
    round_trips: int,
    source: str,
    provider: str,
) -> dict[str, Any]:
    return {
        "host_context_id": f"{provider}:{context_id}",
        "input_tokens": values[0],
        "cache_read_tokens": values[1],
        "cache_write_tokens": values[2],
        "output_tokens": values[3],
        "model": model or "unknown",
        "round_trips": round_trips,
        "usage_source": source,
        "provider": provider,
    }
