"""按宿主结构化输出识别可刷新 watchdog idle 期限的语义进展。"""

from __future__ import annotations

import json


def meaningful_stream_activity(
    lines: list[str], *, terminal_seen: bool
) -> tuple[bool, bool]:
    """识别助手正文、绑定子 Agent 的工具活动或终态。"""

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            value = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(value, dict):
            continue
        event_type = value.get("type")
        if event_type in {"result", "turn.completed", "response.completed"}:
            if not terminal_seen:
                return True, True
            continue
        if event_type == "message" and value.get("is_api_error_message"):
            if not terminal_seen:
                return True, True
            continue
        if event_type == "assistant" and not terminal_seen:
            message = value.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list) and any(
                isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
                and bool(block["text"].strip())
                for block in content
            ):
                return True, terminal_seen
        if event_type in {"assistant", "user"} and not terminal_seen:
            subagent_kind = value.get("subagent" + "_type")
            parent_tool_use_id = value.get("parent_tool_use_id")
            message = value.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            expected_block_type = "tool_use" if event_type == "assistant" else "tool_result"
            if (
                isinstance(subagent_kind, str)
                and bool(subagent_kind.strip())
                and isinstance(parent_tool_use_id, str)
                and bool(parent_tool_use_id.strip())
                and isinstance(content, list)
                and any(
                    isinstance(block, dict)
                    and block.get("type") == expected_block_type
                    for block in content
                )
            ):
                return True, terminal_seen
        if event_type == "item.completed":
            item = value.get("item")
            if isinstance(item, dict) and item.get("type") in {
                "agent_message",
                "assistant_message",
            }:
                return True, terminal_seen
    return False, terminal_seen
