"""读取 Python 项目显式声明的命令参数。"""

from __future__ import annotations

from collections.abc import Mapping

from auto_engineering.project_profile.models import (
    ProjectProfileError,
    ProjectProfileErrorCode,
)

_PROJECT_COMMAND_NAMES = frozenset({
    "install", "lint", "type_check", "test", "build", "browser_e2e",
})


def declared_python_commands(
    pyproject: Mapping[str, object],
) -> dict[str, tuple[str, ...]]:
    """读取项目明确声明的 argv，不经 Shell 拼接或猜测运行器。"""

    tool = pyproject.get("tool")
    if not isinstance(tool, Mapping):
        return {}
    auto_engineering = tool.get("auto-engineering")
    if auto_engineering is None:
        return {}
    if not isinstance(auto_engineering, Mapping):
        raise ProjectProfileError(
            ProjectProfileErrorCode.PROJECT_COMMAND_UNVERIFIED,
            "[tool.auto-engineering] 必须为表",
        )
    raw_commands = auto_engineering.get("commands")
    if raw_commands is None:
        return {}
    if not isinstance(raw_commands, Mapping):
        raise ProjectProfileError(
            ProjectProfileErrorCode.PROJECT_COMMAND_UNVERIFIED,
            "[tool.auto-engineering.commands] 必须为表",
        )
    commands: dict[str, tuple[str, ...]] = {}
    for name, raw_command in raw_commands.items():
        if not isinstance(name, str) or name not in _PROJECT_COMMAND_NAMES:
            raise ProjectProfileError(
                ProjectProfileErrorCode.PROJECT_COMMAND_UNVERIFIED,
                f"[tool.auto-engineering.commands] 不支持命令类型: {name}",
            )
        if (
            not isinstance(raw_command, list)
            or not raw_command
            or any(
                not isinstance(part, str) or not part.strip()
                for part in raw_command
            )
        ):
            raise ProjectProfileError(
                ProjectProfileErrorCode.PROJECT_COMMAND_UNVERIFIED,
                f"命令 {name} 必须是非空字符串参数数组",
            )
        commands[name] = tuple(raw_command)
    return commands
