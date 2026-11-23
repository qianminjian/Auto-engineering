"""深度审计 finding 的共享运行时合同。"""

from __future__ import annotations

from collections.abc import Mapping

SEVERITIES = frozenset({"P0", "P1", "P2"})
AUTHORITY_CLASSES = frozenset({
    "binding_violation", "objective_defect", "advisory", "out_of_scope",
})


def validate_deep_audit_findings(findings: object) -> list[str]:
    """校验 finding 容器及关键字段，避免坏输入被忽略或改变阻断等级。

    未提供 authority_class 时沿用历史默认值 objective_defect；显式提供的值
    必须属于设计规定枚举。数据类 finding 通过属性读取，避免依赖 Gate 模块。
    """
    if not isinstance(findings, list):
        return ["findings 必须是数组"]

    errors: list[str] = []
    for index, finding in enumerate(findings):
        if isinstance(finding, Mapping):
            if "severity" not in finding:
                errors.append(f"finding[{index}] 缺少 severity")
                continue
        elif all(hasattr(finding, field) for field in ("severity", "file", "line", "description")):
            finding = {
                field: getattr(finding, field)
                for field in (
                    "severity", "authority_class", "file", "line", "description",
                )
                if hasattr(finding, field)
            }
        else:
            errors.append(f"finding[{index}] 必须是对象")
            continue

        severity = finding.get("severity")
        if not isinstance(severity, str) or severity not in SEVERITIES:
            errors.append(f"finding[{index}] severity 非法")
        authority_class = finding.get("authority_class", "objective_defect")
        if (
            not isinstance(authority_class, str)
            or authority_class not in AUTHORITY_CLASSES
        ):
            errors.append(f"finding[{index}] authority_class 非法")
        if not isinstance(finding.get("file", ""), str):
            errors.append(f"finding[{index}] file 必须是字符串")
        line = finding.get("line")
        if line is not None and (not isinstance(line, int) or isinstance(line, bool)):
            errors.append(f"finding[{index}] line 必须是整数或 null")
        if not isinstance(finding.get("description", ""), str):
            errors.append(f"finding[{index}] description 必须是字符串")
    return errors
