"""解析 Codex 原生 Worker spawn/wait 回包，不重建原始业务证据。"""

from __future__ import annotations

import json
from collections.abc import Mapping

from auto_engineering.host.worker_native_result_parser import load_native_worker_json

_RAW_RESPONSE_FIELDS = (
    "tool_response_raw",
    "tool_output_raw",
    "tool_result_raw",
    "tool_response",
    "tool_output",
    "tool_result",
)


def raw_hook_response(wire: str) -> bytes | None:
    """从 Hook 原始 JSON 中截取唯一对象回包，不重编码解析后的对象。"""

    decoder = json.JSONDecoder()
    index = 0

    def skip_space(position: int) -> int:
        while position < len(wire) and wire[position] in " \t\r\n":
            position += 1
        return position

    index = skip_space(index)
    if index >= len(wire) or wire[index] != "{":
        return None
    index += 1
    result: bytes | None = None
    seen = False
    try:
        while True:
            index = skip_space(index)
            if wire[index] == "}":
                return result if skip_space(index + 1) == len(wire) else None
            key, index = decoder.raw_decode(wire, index)
            if not isinstance(key, str):
                return None
            index = skip_space(index)
            if wire[index] != ":":
                return None
            start = skip_space(index + 1)
            value, index = decoder.raw_decode(wire, start)
            if key == "tool_response":
                if seen:
                    return None
                seen = True
                if isinstance(value, (dict, list)):
                    result = wire[start:index].encode("utf-8")
            index = skip_space(index)
            if wire[index] == "}":
                return result if skip_space(index + 1) == len(wire) else None
            if wire[index] != ",":
                return None
            index += 1
    except (IndexError, UnicodeEncodeError, ValueError):
        return None


def raw_tool_response(payload: Mapping[str, object]) -> bytes | None:
    """只接收宿主提供的原始文本，禁止把解析后的对象重新序列化。"""

    for field in _RAW_RESPONSE_FIELDS:
        value = payload.get(field)
        if isinstance(value, str):
            return value.encode("utf-8")
        if isinstance(value, bytes):
            return value
    return None


def json_mapping(raw: bytes) -> Mapping[str, object] | None:
    try:
        value = load_native_worker_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, TypeError, ValueError):
        return None
    return value if isinstance(value, Mapping) else None


def native_ids(raw: bytes) -> set[str]:
    value = json_mapping(raw)
    if value is None:
        return set()
    ids: set[str] = set()
    for field in ("receiver_thread_ids", "agent_ids", "thread_ids"):
        candidates = value.get(field)
        if isinstance(candidates, list):
            ids.update(item for item in candidates if isinstance(item, str))
    agent_id = value.get("agent_id")
    if isinstance(agent_id, str) and agent_id:
        ids.add(agent_id)
    for field in ("agents_states", "status"):
        states = value.get(field)
        if isinstance(states, Mapping):
            ids.update(item for item in states if isinstance(item, str))
    return ids


def completed_body(raw: bytes, target_id: str) -> str | None:
    """提取当前 target 的完成正文，不返回 wait 外层包装。"""

    value = json_mapping(raw)
    if value is None:
        return None
    for field in ("agents_states", "status"):
        states = value.get(field)
        if not isinstance(states, Mapping):
            continue
        state = states.get(target_id)
        if isinstance(state, Mapping):
            completed = state.get("completed")
            if isinstance(completed, str) and completed:
                return completed
            # Codex 的真实 wait 回包把完成正文放在 target.message；只接受
            # 可验证的终态 envelope，并原样返回，不重新序列化。
            message = state.get("message")
            if (
                isinstance(message, str)
                and message.strip()
                and message.strip().lower() != "completed"
            ):
                message_mapping = json_mapping(message.encode("utf-8"))
                if message_mapping is not None and message_mapping.get("status") in {
                    "completed", "failed", "cancelled", "timed_out",
                }:
                    return message
        if isinstance(state, str) and state:
            return state
    return None


def wait_status(completed: str | None) -> str:
    if completed is None:
        return "running"
    mapping = json_mapping(completed.encode("utf-8"))
    status = mapping.get("status") if mapping is not None else None
    return status if status in {
        "completed", "failed", "cancelled", "timed_out",
    } else "running"


def native_wait_status(raw: bytes, target_id: str, completed: str | None) -> str:
    """识别 wait target 的终态；正文缺失时只支持 status-only 回写。"""

    if completed is not None:
        return wait_status(completed)
    value = json_mapping(raw)
    if value is None:
        return "running"
    for field in ("agents_states", "status"):
        states = value.get(field)
        if not isinstance(states, Mapping):
            continue
        state = states.get(target_id)
        if isinstance(state, Mapping):
            status = state.get("status")
            if status == "errored":
                return "failed"
            if status in {"completed", "failed", "cancelled", "timed_out"}:
                return status
            completed_value = state.get("completed")
            if isinstance(completed_value, str):
                return wait_status(completed_value)
        elif state == "errored":
            return "failed"
        elif isinstance(state, str) and state in {
            "completed", "failed", "cancelled", "timed_out",
        }:
            return state
    return "running"
