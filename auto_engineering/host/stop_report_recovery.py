"""Stop Report 与当前宿主租约的恢复身份核对。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from auto_engineering.host.runtime_driver import HostRunLeaseStore


def owner_report_lease_is_inactive(
    project_root: Path,
    payload: Mapping[str, Any],
) -> bool:
    """要求有效 HostProcessExit 记录，且同一租约身份当前不再活动。"""

    observation = payload.get("last_host_observation")
    identity = (
        payload.get("continuation", {}).get("action_identity")
        if isinstance(payload.get("continuation"), Mapping)
        else None
    )
    host_session_id = payload.get("host_session_id")
    platform = payload.get("platform")
    build_id = payload.get("build_id")
    generation = (
        identity.get("execution_generation")
        if isinstance(identity, Mapping)
        else None
    )
    fencing_token = (
        identity.get("fencing_token")
        if isinstance(identity, Mapping)
        else None
    )
    if not isinstance(payload.get("lease_cleared"), bool):
        return False
    if (
        not isinstance(observation, Mapping)
        or observation.get("event") != "HostProcessExit"
        or payload.get("termination_category") not in {
            "host_process_exited",
            "host_process_exited_with_continue",
        }
        or not isinstance(host_session_id, str)
        or not isinstance(platform, str)
        or not isinstance(build_id, str)
        or not isinstance(generation, int)
        or isinstance(generation, bool)
        or not isinstance(fencing_token, str)
    ):
        return False
    thread_id = payload.get("thread_id")
    action_message_id = payload.get("action_message_id")
    if not isinstance(thread_id, str) or not isinstance(action_message_id, str):
        return False
    return not HostRunLeaseStore(project_root).contains_identity(
        thread_id=thread_id,
        action_message_id=action_message_id,
        host_session_id=host_session_id,
        build_id=build_id,
        platform=platform,
        execution_generation=generation,
        fencing_token=fencing_token,
    )


__all__ = ["owner_report_lease_is_inactive"]
