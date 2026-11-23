"""从活动租约或 Stop Report 恢复宿主平台身份。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path


def resume_host_platform(root: Path, action: Mapping[str, object]) -> str | None:
    """恢复 active Action 时复用上一次宿主平台，避免合同跨宿主漂移。"""

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.runtime_driver import HostRunLeaseStore

    thread_id = action.get("thread_id")
    message_id = action.get("message_id")
    if not isinstance(thread_id, str) or not isinstance(message_id, str):
        return None

    lease = HostRunLeaseStore(root).load()
    if (
        lease is not None
        and lease.thread_id == thread_id
        and lease.action_message_id == message_id
    ):
        try:
            return HostPlatform(lease.platform).value
        except ValueError:
            return None

    from auto_engineering.host.stop_report import HostStopReportStore

    platform = HostStopReportStore(root).latest_platform_for_action(
        thread_id=thread_id, action_message_id=message_id
    )
    if platform is None:
        return None
    try:
        return HostPlatform(platform).value
    except ValueError:
        return None
