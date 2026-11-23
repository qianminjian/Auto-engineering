"""DeepAuditGate：消费宿主提交的深度审计发现并确定性汇总。

Python/Core 不创建审计 Agent，也不启动第二个协调循环。主 Agent/宿主按当前
Action 合同完成审计后，把受约束的 ``findings`` 放入 Gate contracts；本模块只
负责归一化、去重、重算等级数量和执行阈值判定。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from auto_engineering.gates.base import Gate, GateVerdict
from auto_engineering.loop.deep_audit_contract import validate_deep_audit_findings

__all__ = [
    "DeepAuditFinding", "DeepAuditGate", "DeepAuditReport",
    "audit_file_count_mismatch", "recount_findings",
]

# B6.7a 去重: severity 排序 (值越小越严重, 合并时保留最严重)
_SEV_RANK = {"P0": 0, "P1": 1, "P2": 2}


def audit_file_count_mismatch(
    reported_count: object,
    scope_files: object,
) -> str | None:
    """只接受与 Core 审计文件范围一致的严格整数计数。"""

    if (
        isinstance(scope_files, (str, bytes))
        or not isinstance(scope_files, Sequence)
        or any(not isinstance(path, str) or not path.strip() for path in scope_files)
    ):
        return "Core 提供的审计文件范围无效，不能确认审计覆盖数。"
    expected_count = len(set(scope_files))
    if type(reported_count) is not int:
        return (
            "total_audited_files 必须是整数，不能由布尔值或其他类型代替；"
            f"请按 Core 指定范围填写 expected={expected_count}。"
        )
    if reported_count != expected_count:
        return (
            "审计报告文件数与 Core 指定范围不一致："
            f"expected={expected_count}, reported={reported_count}。"
        )
    return None


def _normalize_agent_source(raw: object) -> list[str]:
    """入参 agent_source (单 Agent str / 已是 list / 空) 归一化为去空元素的 list[str]."""
    if isinstance(raw, list):
        return [str(s) for s in raw if str(s)]
    if isinstance(raw, str):
        return [raw] if raw else []
    return []


def _dedup_key(f: DeepAuditFinding) -> tuple[str, int | None, str]:
    """去重键 = (file, line, description[:40] 归一化小写去空白) — B6.7a."""
    norm_desc = "".join(f.description[:40].split()).lower()
    return (f.file, f.line, norm_desc)


def _merge_sources(existing: list[str], incoming: list[str]) -> list[str]:
    """按首次出现顺序合并两个 agent_source 列表, 去重."""
    merged = list(existing)
    for s in incoming:
        if s not in merged:
            merged.append(s)
    return merged


def _dedup_findings(findings: list[DeepAuditFinding]) -> list[DeepAuditFinding]:
    """确定性去重 (B6.7a): 同键碰撞保留最高 severity, 合并 agent_source, 保持首现顺序.

    Agent 报的 p0/p1/p2 count 仅供参考 — 调用方基于本函数返回值重算为准.
    """
    by_key: dict[tuple[str, int | None, str], DeepAuditFinding] = {}
    for f in findings:
        key = _dedup_key(f)
        kept = by_key.get(key)
        if kept is None:
            by_key[key] = f
            continue
        # 碰撞: 合并 agent_source; severity 取更严重者 (连带其 dimension/evidence/fix)
        merged_src = _merge_sources(kept.agent_source, f.agent_source)
        if _SEV_RANK.get(f.severity, 9) < _SEV_RANK.get(kept.severity, 9):
            f.agent_source = merged_src
            by_key[key] = f
        else:
            kept.agent_source = merged_src
    return list(by_key.values())


def _finding_from_dict(d: dict) -> DeepAuditFinding:
    """原始 finding dict → DeepAuditFinding (缺字段给默认, agent_source 归一化)."""
    return DeepAuditFinding(
        severity=d.get("severity", "P2"),
        dimension=d.get("dimension", ""),
        file=d.get("file", ""),
        line=d.get("line"),
        description=d.get("description", ""),
        evidence=d.get("evidence", ""),
        suggested_fix=d.get("suggested_fix", ""),
        design_section=d.get("design_section") or d.get("section") or "",
        agent_source=_normalize_agent_source(d.get("agent_source")),
        authority_class=d.get("authority_class", "objective_defect"),
    )


def _finding_to_dict(f: DeepAuditFinding) -> dict:
    return {
        "severity": f.severity, "dimension": f.dimension, "file": f.file,
        "line": f.line, "description": f.description, "evidence": f.evidence,
        "suggested_fix": f.suggested_fix,
        "design_section": f.design_section,
        "agent_source": f.agent_source,
        "authority_class": f.authority_class,
    }


def recount_findings(raw_findings: list) -> tuple[list[dict], int, int, int]:
    """B6.7a 权威求值入口: 原始 findings → (去重后 dict 列表, p0, p1, p2).

    Agent 报的 p0/p1/p2 count 仅供参考 — 本函数去重后重算为权威计数.
    DeepAuditGate.run() 与 tick 编排 (plate/system_deep_audit 路由) 共用此入口,
    消解 '路由信任 Agent 自报计数' 的静默失效 (§B6.7a line 1068)。
    """
    errors = validate_deep_audit_findings(raw_findings)
    if errors:
        raise ValueError("; ".join(errors))

    parsed: list[DeepAuditFinding] = []
    for f in raw_findings or []:
        if isinstance(f, DeepAuditFinding):
            f.agent_source = _normalize_agent_source(f.agent_source)
            parsed.append(f)
        elif isinstance(f, Mapping):
            parsed.append(_finding_from_dict(dict(f)))
    deduped = _dedup_findings(parsed)
    blocking = [
        f for f in deduped
        if f.authority_class in {"binding_violation", "objective_defect"}
    ]
    p0 = sum(1 for f in blocking if f.severity == "P0")
    p1 = sum(1 for f in blocking if f.severity == "P1")
    p2 = sum(1 for f in blocking if f.severity == "P2")
    return [_finding_to_dict(f) for f in deduped], p0, p1, p2


@dataclass
class DeepAuditFinding:
    """单条深度审计发现.

    B6.7a: agent_source 为 list[str] — 一条问题被多个并行子 Agent
    (architecture/code_quality/engineering) 命中时合并为多元素列表 (命中越多置信越高).
    """

    severity: str  # P0 | P1 | P2
    dimension: str  # 架构合理性 | 代码质量 | 工程化规范 | 代码逻辑虚化度 | 团队协作友好度
    file: str  # 相对路径
    line: int | None
    description: str
    evidence: str
    suggested_fix: str
    design_section: str = ""  # 关联设计章节 (refine 路由使用)
    agent_source: list[str] = field(default_factory=list)  # 命中的 agent role 列表
    authority_class: str = "objective_defect"


@dataclass
class DeepAuditReport:
    """深度审计汇总报告."""

    findings: list[DeepAuditFinding] = field(default_factory=list)
    p0_count: int = 0
    p1_count: int = 0
    p2_count: int = 0
    total_audited_files: int = 0
    audit_duration_ms: int = 0


class DeepAuditGate(Gate):
    """深度审计结果 Gate；不负责 Agent 调度或宿主会话创建。

    多角色审计若被宿主采用，必须在边界上汇总成一个当前 Action 的
    ``findings`` 合同；Gate 内部只保留一条确定性求值路径。

    Args:
        project_root: 项目根目录路径.
        p1_threshold: P1 数量上限 (默认 6). P0 任何数量都 fail.
    """

    name = "deep_audit"
    # v5.5 §B6.5: DeepAuditGate 在 critic APPROVE 后运行, 仅 critic stage

    def __init__(self, p1_threshold: int = 6):
        self._p1_threshold = p1_threshold

    def run(self, project_root: Path) -> GateVerdict:
        """执行 DeepAudit, 返回 GateVerdict.

        ``contracts`` 是宿主提交的当前 Action 结果，不是隐式的第二调度入口。

        Returns:
            GateVerdict (passed + details + suggestions).
        """
        report = DeepAuditReport()
        findings_raw = self.contracts.get("findings", []) if self.contracts else []
        if self.contracts and (
            "audit_scope_files" in self.contracts
            or "total_audited_files" in self.contracts
        ):
            scope_files = self.contracts.get("audit_scope_files")
            mismatch = audit_file_count_mismatch(
                self.contracts.get("total_audited_files"),
                scope_files,
            )
            if mismatch:
                return GateVerdict(
                    gate_name=self.name,
                    passed=False,
                    message="DeepAuditGate: " + mismatch,
                    details={
                        "p0_count": 0,
                        "p1_count": 0,
                        "p2_count": 0,
                        "total_audited_files": 0,
                        "input_errors": [mismatch],
                        "findings": [],
                    },
                    suggestions=["按 Core 指定范围完成审计并重新提交准确文件数。"],
                )
            if isinstance(scope_files, Sequence) and not isinstance(
                scope_files, (str, bytes)
            ):
                report.total_audited_files = len(set(scope_files))
        # B6.7a: 去重 + 重算为权威计数 (与 tick 编排共用同一入口, 见 recount_findings)
        input_errors = validate_deep_audit_findings(findings_raw)
        if input_errors:
            return GateVerdict(
                gate_name=self.name,
                passed=False,
                message="DeepAuditGate: 输入无效，拒绝继续审计",
                details={"input_errors": input_errors, "findings": []},
            )
        deduped, p0, p1, p2 = recount_findings(findings_raw)
        report.findings = [_finding_from_dict(d) for d in deduped]
        report.p0_count, report.p1_count, report.p2_count = p0, p1, p2

        passed = p0 == 0 and p1 <= self._p1_threshold

        details = {
            "p0_count": p0,
            "p1_count": p1,
            "p2_count": p2,
            "p1_threshold": self._p1_threshold,
            "total_audited_files": report.total_audited_files,
            "findings": [
                {
                    "severity": d["severity"],
                    "dimension": d["dimension"],
                    "file": d["file"],
                    "line": d["line"],
                    "description": d["description"],
                    "agent_source": d["agent_source"],
                }
                for d in deduped
            ],
        }

        suggestions = (
            [d["suggested_fix"] for d in deduped if d["suggested_fix"]]
            if not passed
            else []
        )

        message = (
            f"DeepAuditGate: {'PASS' if passed else 'FAIL'} "
            f"(P0={p0}, P1={p1}/{self._p1_threshold}, P2={p2})"
        )

        return GateVerdict(
            gate_name=self.name,
            passed=passed,
            message=message,
            details=details,
            suggestions=suggestions,
        )
