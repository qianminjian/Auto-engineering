"""验证产品验收读取的 EventStore 位于当前项目根内。"""

from __future__ import annotations

from pathlib import Path


class EventStorePathError(ValueError):
    """EventStore 路径包含符号链接或越出项目根目录。"""


def project_event_store_path(project_root: Path) -> Path:
    """返回项目内 EventStore 路径，拒绝链接组件及根目录逃逸。"""

    root = project_root.resolve()
    database = root / ".ae-state" / "events.db"
    current = root
    for part in database.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise EventStorePathError("PROJECT_EVENT_STORE_PATH_INVALID")
    try:
        if not database.resolve().is_relative_to(root):
            raise EventStorePathError("PROJECT_EVENT_STORE_PATH_INVALID")
    except (OSError, RuntimeError) as exc:
        raise EventStorePathError("PROJECT_EVENT_STORE_PATH_INVALID") from exc
    return database


__all__ = ["EventStorePathError", "project_event_store_path"]
