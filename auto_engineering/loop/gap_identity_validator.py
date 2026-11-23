"""Gap ID 与设计章节身份的确定性校验。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from auto_engineering.engine.state import EngineState
from auto_engineering.loop.actions import ErrorResponse


def validate_gap_identity(
    gaps: object,
    canonical_section_refs: Sequence[str],
    state: EngineState,
) -> ErrorResponse | None:
    """阻止缺失/重复 Gap ID 和非当前设计章节引用进入逐项决策。"""
    if not isinstance(gaps, list):
        return None
    seen: set[str] = set()
    invalid_ids: list[str] = []
    duplicate_ids: list[str] = []
    invalid_refs: list[str] = []
    known_refs = set(canonical_section_refs)
    for index, gap in enumerate(gaps):
        if not isinstance(gap, Mapping):
            continue
        gap_id = gap.get("id")
        if (
            not isinstance(gap_id, str)
            or not gap_id.strip()
            or gap_id != gap_id.strip()
        ):
            invalid_ids.append(f"index-{index}")
            continue
        if gap_id in seen and gap_id not in duplicate_ids:
            duplicate_ids.append(gap_id)
        seen.add(gap_id)
        section_ref = gap.get("design_section_ref")
        if not isinstance(section_ref, str) or not section_ref.strip() or (
            known_refs and section_ref not in known_refs
        ):
            invalid_refs.append(gap_id)
    for code, gap_ids, message in (
        ("GAP_ANALYSIS_ID_INVALID", invalid_ids, "每条 Gap 都必须有非空字符串 id"),
        ("GAP_ANALYSIS_ID_DUPLICATE", duplicate_ids, "Gap id 必须唯一"),
        (
            "GAP_ANALYSIS_SECTION_INVALID", invalid_refs,
            "design_section_ref 必须绑定当前设计文档的 canonical 章节",
        ),
    ):
        if gap_ids:
            encoded = json.dumps(gap_ids, ensure_ascii=False, separators=(",", ":"))
            return ErrorResponse(
                code, f"{code}:gap_ids={encoded}；{message}", state.to_dict(),
            )
    return None


__all__ = ["validate_gap_identity"]
