"""宿主协议错误与持久化 Action 租约的安全绑定检查。"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from pathlib import Path

from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseError
from auto_engineering.loop.event_store import SQLiteEventStore


def should_preserve_active_continue_lease(
    error_view: Mapping[str, object],
    root: Path,
    lease: object,
    *,
    session_id: str,
    platform: str,
) -> bool:
    """错误投影不能清掉 EventStore 仍绑定的同一 CONTINUE 租约。"""

    if (
        error_view.get("action") != "error"
        or not isinstance(lease, HostRunLease)
        or lease.disposition != "CONTINUE"
        or lease.host_session_id != session_id
        or lease.platform != platform
        or error_view.get("thread_id") != lease.thread_id
    ):
        return False
    try:
        event_store_path = root.resolve() / ".ae-state" / "events.db"
        with SQLiteEventStore(event_store_path, read_only=True) as events:
            if events.current_thread() != lease.thread_id:
                return False
            _, active_action = events.load_recovery_bundle(lease.thread_id)
        persisted_lease = HostRunLease.from_action(
            active_action,
            platform=lease.platform,
            host_session_id=lease.host_session_id,
        )
    except (HostRunLeaseError, OSError, RuntimeError, ValueError, sqlite3.Error):
        # EventStore 无法核验时，不把“不知道”当成“可安全删除”。
        return True
    return persisted_lease == lease
