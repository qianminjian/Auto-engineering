"""Prompt Contract 内部模型与注册表。

本模块只描述提示词执行模式、上下文和角色边界，不改变 Action/Result v1.1。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

from auto_engineering.config.constants import _SPAWN_CONFIG


class ExecutionMode(StrEnum):
    """提示词由宿主执行的三种模式。"""

    INLINE = "inline"
    SINGLE_WORKER = "single_worker"
    MULTI_WORKER = "multi_worker"


@dataclass(frozen=True, slots=True)
class StagePromptContract:
    """一个 stage 的稳定提示词交付契约。"""

    stage: str
    execution_mode: ExecutionMode
    required_context: tuple[str, ...]
    worker_roles: tuple[str, ...] = ()
    optional_context: tuple[str, ...] = ()
    artifact_kinds: tuple[str, ...] = ()
    max_context_bytes: int = 65_536


_CONTRACTS: Mapping[str, StagePromptContract] = MappingProxyType({
    "gap_scan": StagePromptContract(
        "gap_scan",
        ExecutionMode.INLINE,
        (
            "design_doc_path", "project_root", "requirement",
            "project_profile_summary", "host_design_sections",
            "section_findings_template",
        ),
        optional_context=("design_authority", "design_decision_ledger"),
    ),
    "research": StagePromptContract(
        "research",
        ExecutionMode.INLINE,
        ("gap", "knowledge_sources", "requirement"),
        optional_context=("design_authority", "design_decision_ledger"),
    ),
    "architect": StagePromptContract(
        "architect",
        ExecutionMode.SINGLE_WORKER,
        (
            "requirement", "design_doc_path", "valid_plate_keys",
            "project_profile_summary",
        ),
        ("architect",),
        (
            "feedback", "research_and_design_context", "plan_revision",
            "design_authority", "design_decision_ledger", "batch_id_policy",
            "engineering_sections", "gap_decisions",
            "canonical_design_item_refs",
        ),
        ("design_document",),
    ),
    "developer": StagePromptContract(
        "developer",
        ExecutionMode.SINGLE_WORKER,
        (
            "requirement", "feedback", "batch_id", "component", "tasks",
            "project_profile_summary",
        ),
        ("developer",),
        optional_context=(
            "task_guidance", "git_authorized", "design_authority",
            "design_decision_ledger", "engineering_sections",
        ),
        artifact_kinds=("design_document", "test_evidence"),
    ),
    "critic": StagePromptContract(
        "critic",
        ExecutionMode.SINGLE_WORKER,
        ("requirement", "files_changed", "test_results", "design_scope"),
        ("critic",),
        (
            "commit_hash", "design_authority", "design_decision_ledger",
            "assurance_scope", "engineering_sections",
        ),
        ("diff", "test_evidence"),
    ),
    "component_verifier": StagePromptContract(
        "component_verifier",
        ExecutionMode.SINGLE_WORKER,
        (
            "component", "design_section", "design_spec", "implementation_files",
            "project_profile_summary",
        ),
        ("component_verifier",),
        ("design_authority", "design_decision_ledger", "engineering_sections",
         "allowed_design_items"),
        artifact_kinds=("design_document", "source_snapshot"),
    ),
    "plate_deep_audit": StagePromptContract(
        "plate_deep_audit",
        ExecutionMode.MULTI_WORKER,
        ("plate", "components", "audit_scope"),
        ("contract_dataflow", "architecture", "code_quality_virtualization"),
        ("design_authority", "design_decision_ledger", "engineering_sections"),
        artifact_kinds=("audit_report", "source_snapshot"),
    ),
    "system_verifier": StagePromptContract(
        "system_verifier",
        ExecutionMode.SINGLE_WORKER,
        (
            "design_doc_path", "file_list", "component_coverage",
            "project_profile_summary",
        ),
        ("system_verifier",),
        ("design_authority", "design_decision_ledger", "engineering_sections"),
        artifact_kinds=("design_document", "coverage_report"),
    ),
    "system_deep_audit": StagePromptContract(
        "system_deep_audit",
        ExecutionMode.MULTI_WORKER,
        ("coverage_map", "audit_scope"),
        (
            "architecture",
            "code_quality",
            "engineering",
            "virtualization",
            "team_design_coverage",
        ),
        ("design_authority", "design_decision_ledger"),
        artifact_kinds=("audit_report", "coverage_report", "source_snapshot"),
    ),
})


def default_prompt_contracts() -> Mapping[str, StagePromptContract]:
    """返回进程内只读的默认契约注册表。"""

    return _CONTRACTS


def validate_contract_registry(
    contracts: Mapping[str, StagePromptContract],
) -> list[str]:
    """检查契约、spawn 配置和多 Agent 模板布局是否一致。"""

    errors: list[str] = []
    role_dir = Path(__file__).resolve().parent / "roles"

    for stage, contract in contracts.items():
        spawn = _SPAWN_CONFIG.get(stage)
        expected_count = 0 if spawn is None else int(spawn["count"])

        if expected_count == 0:
            if contract.execution_mode is not ExecutionMode.INLINE:
                errors.append(f"{stage}: 非 spawn stage 必须使用 inline")
            if contract.worker_roles:
                errors.append(f"{stage}: inline stage 不应声明 worker_roles")
            continue

        expected_mode = (
            ExecutionMode.SINGLE_WORKER
            if expected_count == 1
            else ExecutionMode.MULTI_WORKER
        )
        if contract.execution_mode is not expected_mode:
            errors.append(
                f"{stage}: execution_mode={contract.execution_mode.value}, "
                f"期望 {expected_mode.value}"
            )
        if len(contract.worker_roles) != expected_count:
            errors.append(
                f"{stage}: worker_roles={len(contract.worker_roles)}, "
                f"期望 {expected_count}"
            )

        if expected_count > 1:
            prompt_path = role_dir / f"{stage}.md"
            try:
                section_count = len(
                    prompt_path.read_text(encoding="utf-8").split("\n***\n")
                )
            except (OSError, UnicodeDecodeError):
                errors.append(f"{stage}: 无法读取多 Agent 角色模板")
                continue
            if section_count != expected_count + 1:
                errors.append(
                    f"{stage}: 模板分区={section_count}, "
                    f"期望 {expected_count + 1}"
                )

    return errors


__all__ = [
    "ExecutionMode",
    "StagePromptContract",
    "default_prompt_contracts",
    "validate_contract_registry",
]
