"""解析宿主流中的真实工具拒绝，忽略普通文本里的错误码引用。"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

_SAFE_REFUSAL_MARKERS = (
    ("NATIVE_LAUNCH_PROMPT_MISMATCH", "native_launch_prompt_mismatch"),
    ("NATIVE_WORKER_OUTCOME_PATH_MISMATCH", "native_worker_outcome_path_mismatch"),
    ("NATIVE_WORKER_OUTCOME_MUTATION_FORBIDDEN", "native_worker_outcome_mutation_forbidden"),
    ("NATIVE_WORKER_STOP_FORBIDDEN", "native_worker_stop_forbidden"),
    ("NATIVE_WORKER_PROMPT_READ_FORBIDDEN", "native_worker_prompt_read_forbidden"),
    ("NATIVE_ACTIVE_ACTION_UNAVAILABLE", "native_active_action_unavailable"),
    ("NATIVE_WORKER_OUTCOME_INVALID", "native_worker_outcome_invalid"),
    ("NATIVE_RESULT_PATH_MISMATCH", "native_result_path_mismatch"),
    ("NATIVE_RECORD_ARGUMENTS_MISSING", "native_record_arguments_missing"),
    ("NATIVE_RECORD_WORKER_MISMATCH", "native_record_worker_mismatch"),
    ("NATIVE_PROJECT_ROOT_MISMATCH", "native_project_root_mismatch"),
    ("NATIVE_FINALIZE_PATH_MISMATCH", "native_finalize_path_mismatch"),
    ("NATIVE_RESULT_REPAIR_EXHAUSTED", "native_result_repair_exhausted"),
    ("NATIVE_RESULT_REPAIR_STATE_INVALID", "native_result_repair_state_invalid"),
)


def _is_failed_tool_result(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    event_type = value.get("type")
    if event_type == "tool_result":
        return value.get("is_error") is True
    return (
        isinstance(event_type, str)
        and event_type in {"tool_call_output", "function_call_output"}
        and (
            value.get("is_error") is True
            or value.get("status") in {"failed", "error"}
        )
    )


def _failed_tool_results(event: object) -> list[object]:
    """只检查宿主事件中的直接工具结果，不向下解析工具输出正文。"""
    if not isinstance(event, dict):
        return []
    event_type = event.get("type")
    if event_type == "user":
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return []
        return [item for item in content if _is_failed_tool_result(item)]
    if event_type == "item.completed":
        item = event.get("item")
        return [item] if _is_failed_tool_result(item) else []
    return [event] if _is_failed_tool_result(event) else []


def count_protocol_refusals(lines: Iterable[str], pattern: re.Pattern[str]) -> int:
    """按宿主事件中的直接失败工具结果计数，忽略 Hook 合成文本与嵌套回执。"""
    refusals = 0
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            # 无法确认失败工具边界时不把普通文本误算为拒绝。
            continue
        refusals += sum(
            pattern.search(json.dumps(result, ensure_ascii=False)) is not None
            for result in _failed_tool_results(event)
        )
    return refusals


def protocol_refusal_categories(
    lines: Iterable[str], pattern: re.Pattern[str]
) -> dict[str, int]:
    """只返回白名单类别和数量，不返回失败回执正文。"""
    categories: dict[str, int] = {}
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        for result in _failed_tool_results(event):
            serialized = json.dumps(result, ensure_ascii=False)
            if pattern.search(serialized) is None:
                continue
            category = next(
                (
                    safe_category
                    for marker, safe_category in _SAFE_REFUSAL_MARKERS
                    if marker in serialized
                ),
                "hook_blocked" if "Blocked by hook" in serialized else "other_protocol_refusal",
            )
            categories[category] = categories.get(category, 0) + 1
    return categories


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt_output")
    parser.add_argument("pattern")
    args = parser.parse_args(argv)
    try:
        with open(args.attempt_output, encoding="utf-8", errors="replace") as stream:
            categories = protocol_refusal_categories(stream, re.compile(args.pattern))
    except OSError:
        print("HOST_PROTOCOL_REFUSALS: diagnostic_unavailable=1")
        return 0
    summary = ", ".join(
        f"{category}={count}" for category, count in sorted(categories.items())
    ) or "other_protocol_refusal=unknown"
    print(f"HOST_PROTOCOL_REFUSALS: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
