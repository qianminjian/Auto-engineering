"""Critic Assurance Result 拒绝后的确定性修复提示。"""

from __future__ import annotations

import re


def critic_repair_guidance(
    error_code: object,
    rejection_message: str,
    rejection_violations: object,
) -> str:
    """指导 Coordinator 修正 Assurance 语义字段，不重做已完成的 Critic。"""

    violations = (
        {item for item in rejection_violations if isinstance(item, str)}
        if isinstance(rejection_violations, list)
        else set()
    )
    guidance: list[str] = []
    if (
        "COORDINATOR_FIELD_TYPE_INVALID:assurance_bundle:object" in violations
        or "COORDINATOR_FIELD_TYPE_INVALID:assurance_bundle:object"
        in rejection_message
    ):
        guidance.append(
            "assurance_bundle 必须是 JSON object，不能是字符串或数组；"
            "对象至少包含 component_verification 和 system_audit 两个 object，"
            "其内部字段严格按当前 Action 的 expected_format 提交。"
        )
    if error_code == "ASSURANCE_AUDIT_FILE_COUNT_MISMATCH":
        diagnostics = "\n".join([rejection_message, *sorted(violations)])
        match = re.search(r"\bexpected=(\d+)\b", diagnostics)
        expected = f"expected={match.group(1)}" if match else "Core 指定的 expected 数值"
        guidance.append(
            f"system_audit.total_audited_files 必须等于 {expected}；"
            "该值是当前 Core 审计文件范围的去重文件数，不是 findings 数、目录数或扫描命中数。"
            "保留当前 Action 和已完成 Critic outcome，只修正 Coordinator 结果。"
        )
    if not guidance:
        return ""
    guidance.append(
        "不得重启 Critic Worker，也不得读取 spawn.invocations[].prompt_ref；"
        "只用当前 Action 与已提交 Worker outcome 修复当前 Coordinator payload，"
        "然后继续当前 Action 的 finalize、validate、submit。"
    )
    return "".join(guidance)


__all__ = ["critic_repair_guidance"]
