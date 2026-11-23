"""Outcome Journal 中拒绝事实的最小构造器。"""

import re
from collections.abc import Mapping, Sequence
from typing import Any


def assembly_rejection(
    *, error_code: str, violations: Sequence[str], candidate_sha256: str,
) -> dict[str, Any]:
    return {
        "error_code": error_code,
        "violations": list(violations),
        "candidate_sha256": candidate_sha256,
        "candidate_result_message_id": None,
        "rejection_source": "assembly",
    }


def core_rejection(
    *, error_code: str, violations: Sequence[str], record: Mapping[str, Any],
) -> dict[str, Any]:
    result = record.get("result")
    result_message_id = result.get("message_id") if isinstance(result, Mapping) else None
    return {
        "error_code": error_code,
        "violations": list(violations),
        "candidate_sha256": record.get("fingerprint"),
        "candidate_result_message_id": result_message_id,
        "rejection_source": "core_result",
    }


def safe_core_rejection_violations(
    error_code: str,
    message: object,
    violations: Sequence[str],
) -> list[str]:
    """保留白名单修复事实，不持久化任意 Core/用户原文。"""

    safe = list(violations)
    if not isinstance(message, str):
        return safe
    if error_code == "ASSURANCE_AUDIT_FILE_COUNT_MISMATCH":
        match = re.search(r"\bexpected=(\d+),\s*reported=(\d+)\b", message)
        if match:
            safe.append(
                "ASSURANCE_AUDIT_FILE_COUNT_MISMATCH:"
                f"expected={match.group(1)},reported={match.group(2)}"
            )
    elif (
        error_code == "ARCHITECT_PLAN_INVALID"
        and "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID" in message
    ):
        match = re.search(
            r"测试任务\s+([A-Za-z0-9._-]+).*?不得依赖实现任务\s+"
            r"([A-Za-z0-9._-]+)",
            message,
        )
        if match is None:
            match = re.search(
                r"普通测试任务\s+([A-Za-z0-9._-]+).*?实现\s+"
                r"([A-Za-z0-9._-]+)",
                message,
            )
        if match is None:
            implementation_first = re.search(
                r"实现任务\s+([A-Za-z0-9._-]+).*?依赖测试任务\s+"
                r"([A-Za-z0-9._-]+)",
                message,
            )
            if implementation_first is not None:
                match = implementation_first
                detail = (
                    f":test={match.group(2)},implementation={match.group(1)}"
                )
            else:
                missing_tests = re.search(
                    r"缺失的测试任务\s*id\s*[:：]\s*"
                    r"([A-Za-z0-9._-]+(?:\s*,\s*[A-Za-z0-9._-]+)*)",
                    message,
                )
                test_ids = (
                    [item.strip() for item in missing_tests.group(1).split(",")]
                    if missing_tests is not None else []
                )
                detail = (
                    ":missing_tests=" + ",".join(test_ids)
                    if test_ids and all(
                        re.fullmatch(r"[A-Za-z0-9._-]+", item)
                        for item in test_ids
                    )
                    else ""
                )
        else:
            detail = (
                f":test={match.group(1)},implementation={match.group(2)}"
            )
        safe.append("ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID" + detail)
    return list(dict.fromkeys(safe))


__all__ = [
    "assembly_rejection",
    "core_rejection",
    "safe_core_rejection_violations",
]
