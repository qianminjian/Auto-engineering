"""检查 Codex 原始回合顺序和宿主记录的写入边界。"""

from __future__ import annotations

import json
from pathlib import Path

from auto_engineering.host.native_launch_messages import NativeLaunchGuardError
from auto_engineering.host.native_launch_paths import resolved_mutation_targets


class L3HostOutputError(ValueError):
    """原始宿主流缺失、改写或与场景身份冲突。"""


def _check_changes(item: dict[str, object], root: Path | None) -> None:
    changes = item.get("changes")
    if root is None or not isinstance(changes, list) or not changes:
        raise L3HostOutputError("L3_CODEX_CHANGE_INVALID")
    for change in changes:
        path = change.get("path") if isinstance(change, dict) else None
        if not isinstance(path, str) or not path.strip():
            raise L3HostOutputError("L3_CODEX_CHANGE_INVALID")
        try:
            resolved_mutation_targets([path], root)
        except NativeLaunchGuardError as exc:
            raise L3HostOutputError("L3_CODEX_WRITE_OUTSIDE_PROJECT") from exc


def codex_jsonl(
    raw: bytes, *, completed: bool, root: Path | None = None,
) -> tuple[str, ...]:
    try:
        lines = [json.loads(line) for line in raw.splitlines()]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID") from exc
    if not lines or any(not isinstance(item, dict) for item in lines):
        raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID")
    session_ids: list[str] = []
    in_turn = False
    last_type = None
    for event in lines:
        kind = event.get("type")
        if not isinstance(kind, str) or not kind:
            raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID")
        if kind == "thread.started":
            if session_ids and last_type != "turn.completed":
                raise L3HostOutputError("L3_CODEX_OUTPUT_NOT_TERMINAL")
            session_id = event.get("thread_id")
            if not isinstance(session_id, str) or not session_id.strip() or session_id in session_ids:
                raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID")
            session_ids.append(session_id)
            last_type = kind
            continue
        if not session_ids:
            raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID")
        last_type = kind
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "file_change":
            _check_changes(item, root)
        if kind == "turn.started":
            if in_turn:
                raise L3HostOutputError("L3_CODEX_TURN_SEQUENCE_INVALID")
            in_turn = True
            continue
        if kind == "turn.failed":
            raise L3HostOutputError("L3_CODEX_TURN_FAILED")
        if kind != "turn.completed":
            continue
        if not in_turn:
            raise L3HostOutputError("L3_CODEX_TURN_SEQUENCE_INVALID")
        in_turn = False
        usage = event.get("usage")
        if not isinstance(usage, dict) or any(
            isinstance(usage.get(key), bool)
            or not isinstance(usage.get(key), int)
            or usage[key] < 0
            for key in ("input_tokens", "output_tokens")
        ):
            raise L3HostOutputError("L3_CODEX_USAGE_MISSING")
    # 仅受控恢复的第一次运行允许在末轮执行中断开。
    if last_type != "turn.completed" and (completed or not in_turn):
        raise L3HostOutputError("L3_CODEX_OUTPUT_NOT_TERMINAL")
    return tuple(session_ids)
