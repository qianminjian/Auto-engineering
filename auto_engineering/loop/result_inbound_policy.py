"""Inbound Result 的 PII 策略 canonical service。"""

from __future__ import annotations

import logging
from typing import Protocol

from auto_engineering.config.runtime_config import RuntimeConfig
from auto_engineering.engine.state import EngineState
from auto_engineering.loop.actions import ErrorResponse
from auto_engineering.pii.redactor import PIIRedactionKeyCollision, PIIRedactor

_logger = logging.getLogger("ae.loop.result_inbound_policy")

# spawn token 后续会与 active Action 精确比较；attestation 另行扫描但不原地改写。
_PII_SKIP_FIELDS = frozenset({"spawn_proof_token"})
_PII_INTEGRITY_FIELDS = frozenset({"worker_attestations"})


class InboundPiiTarget(Protocol):
    """PII 策略所需的最小 Orchestrator 视图。"""

    _pii_enabled: bool
    _pii_redactor: PIIRedactor | None
    _runtime_config: RuntimeConfig
    _state: EngineState | None


def apply_inbound_pii_policy(target: InboundPiiTarget, result: dict) -> dict | ErrorResponse:
    """T109d L3: inbound result JSON PII scan/redact/block."""
    if not target._pii_enabled or not target._pii_redactor:
        return result
    preserved = {key: value for key, value in result.items() if key in _PII_SKIP_FIELDS}
    inbound = target._runtime_config.pii_inbound
    if inbound == "redact":
        integrity_findings = target._pii_redactor.scan_dict({
            key: result[key] for key in _PII_INTEGRITY_FIELDS if key in result
        })
        if integrity_findings:
            return _pii_error(
                target,
                integrity_findings,
                "宿主证明含有 PII，不能在不破坏证明完整性的前提下脱敏，已安全拒绝",
            )
        preserved.update({
            key: result[key] for key in _PII_INTEGRITY_FIELDS if key in result
        })
        scannable = {
            key: value for key, value in result.items()
            if key not in _PII_SKIP_FIELDS | _PII_INTEGRITY_FIELDS
        }
        try:
            redacted = target._pii_redactor.redact_dict(scannable)
        except PIIRedactionKeyCollision:
            s = target._state
            return ErrorResponse(
                error_code="PII_REDACTION_KEY_COLLISION",
                message="PII 脱敏导致字段名冲突，已安全拒绝结果；请调整字段名后重试",
                current_state=s.to_dict() if s else None,
            )
        # redact_dict(dict) → dict (list 分支不可能，因输入类型为 dict)
        if isinstance(redacted, dict):
            return {**redacted, **preserved}
        return result
    scannable = {key: value for key, value in result.items() if key not in _PII_SKIP_FIELDS}
    findings = target._pii_redactor.scan_dict(scannable)
    if findings:
        if inbound == "block":
            return _pii_error(target, findings, "审查 result JSON 中的 PII 字段后重试")
        _log_pii_findings(findings)
    return result


def _log_pii_findings(findings: list[dict]) -> str:
    by_cat: dict[str, int] = {}
    for finding in findings:
        category = str(finding.get("category", "unknown"))
        by_cat[category] = by_cat.get(category, 0) + 1
    summary = ", ".join(f"{category}:{count}" for category, count in sorted(by_cat.items())[:3])
    _logger.warning("PII detected in inbound result: %d matches (%s)", len(findings), summary)
    return summary


def _pii_error(
    target: InboundPiiTarget,
    findings: list[dict],
    detail: str,
) -> ErrorResponse:
    summary = _log_pii_findings(findings)
    state = target._state
    return ErrorResponse(
        error_code="PII_BLOCKED_INBOUND",
        message=f"入站结果发现 {len(findings)} 项 PII（{summary}）；{detail}",
        current_state=state.to_dict() if state else None,
    )

def _apply_result_to_state(self, result: dict) -> None:
    """只准备 Architect 的瞬时 Candidate；持久结果由 Handler 事件提交。"""
