"""原生工具写入目标及符号链接展开。"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from auto_engineering.host.native_launch_messages import NativeLaunchGuardError


def _apply_patch_target_paths(tool_input: Mapping[str, object]) -> list[str]:
    """从 apply_patch wire 输入中提取实际写入目标。"""

    patch = tool_input.get("patch")
    if not isinstance(patch, str):
        patch = tool_input.get("input")
    if not isinstance(patch, str):
        patch = tool_input.get("command")
    if not isinstance(patch, str):
        raise NativeLaunchGuardError("NATIVE_PATCH_TARGET_UNPARSEABLE")
    targets: list[str] = []
    update_open = False
    for line in patch.splitlines():
        match = re.match(r"^\*\*\* (?:Add|Update|Delete) File:\s*(.+?)\s*$", line)
        if match is not None:
            targets.append(match.group(1))
            update_open = line.startswith("*** Update File:")
            continue
        move = re.match(r"^\*\*\* Move to:\s*(.+?)\s*$", line)
        if move is not None:
            if not update_open:
                raise NativeLaunchGuardError("NATIVE_PATCH_TARGET_UNPARSEABLE")
            targets.append(move.group(1))
            update_open = False
        elif line.startswith("*** ") and not line.startswith((
            "*** Begin Patch", "*** End Patch", "*** End of File",
        )):
            raise NativeLaunchGuardError("NATIVE_PATCH_TARGET_UNPARSEABLE")
    if not targets:
        raise NativeLaunchGuardError("NATIVE_PATCH_TARGET_UNPARSEABLE")
    return targets


def mutation_target_paths(
    tool_name: str, tool_input: Mapping[str, object],
) -> list[str]:
    if tool_name == "apply_patch":
        return _apply_patch_target_paths(tool_input)
    path = tool_path(tool_input)
    if path is None or any(
        tool_input[key] != path for key in ("file_path", "filepath", "path") if key in tool_input
    ):
        raise NativeLaunchGuardError("AE_STATE_MUTATION_UNPARSEABLE")
    return [path]


def resolved_mutation_targets(values: Sequence[str], project_root: Path) -> list[str]:
    """保留原始写入目标，同时检查符号链接和路径折叠后的真实目标。"""

    try:
        root = project_root.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise NativeLaunchGuardError("AE_STATE_MUTATION_UNPARSEABLE") from exc
    expanded: list[str] = []
    for value in values:
        try:
            target = Path(value)
            candidate = target if target.is_absolute() else root / target
            resolved = candidate.resolve()
            # 删除、移动和替换符号链接时，实际修改的是父目录中的目录项。
            parent = candidate.parent.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise NativeLaunchGuardError("AE_STATE_MUTATION_UNPARSEABLE") from exc
        if not parent.is_relative_to(root) or root not in resolved.parents:
            raise NativeLaunchGuardError("NATIVE_WRITE_OUTSIDE_PROJECT")
        expanded.extend((value, str(resolved)))
    return expanded


def tool_path(tool_input: Mapping[str, object]) -> str | None:
    for key in ("file_path", "filepath", "path"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value
    return None
