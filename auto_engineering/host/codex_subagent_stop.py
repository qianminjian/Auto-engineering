"""Codex SubagentStop 生命周期观察；不产生业务 outcome。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path


def capture_codex_subagent_stop(payload: Mapping[str, object]) -> str:
    """只记录当前 owner session 中唯一绑定的 Worker 终态观察。"""

    cwd = payload.get("cwd")
    session_id = payload.get("session_id")
    agent_id = payload.get("agent_id")
    if (
        not isinstance(cwd, str)
        or not isinstance(session_id, str)
        or not isinstance(agent_id, str)
        or not agent_id
    ):
        return "Auto-Engineering Worker 终态观察未记录：Hook 身份字段缺失"
    from auto_engineering.host import HostPlatform
    from auto_engineering.host.codex_hooks import _worker_for_target, _write_native_bytes
    from auto_engineering.host.codex_native_result import json_mapping
    from auto_engineering.host.lease_lock import exclusive_file_lock
    from auto_engineering.host.native_launch_guard import (
        NativeLaunchGuardError,
        active_native_workers,
    )
    from auto_engineering.host.runtime_driver import HostRunLeaseStore
    from auto_engineering.host.subagent_stop_observation import (
        record_subagent_stop_observation,
        stopped_owner_worker_context,
    )

    root = Path(cwd).resolve()
    try:
        lease = HostRunLeaseStore(root).load()
        if lease is None:
            context = stopped_owner_worker_context(
                root,
                platform=HostPlatform.CODEX,
                owner_session_id=session_id,
            )
            workers = list(context.workers) if context is not None else None
            action_message_id = (
                context.action_message_id if context is not None else None
            )
        else:
            context = None
            action_message_id = lease.action_message_id
            workers = active_native_workers(
                project_root=root, platform=HostPlatform.CODEX,
            )
    except (NativeLaunchGuardError, OSError, TypeError, ValueError):
        return "Auto-Engineering Worker 终态观察未记录：当前 Action 不可用"
    if (
        not workers
        or not isinstance(action_message_id, str)
        or not action_message_id
        or (lease is not None and lease.host_session_id != session_id)
        or (lease is None and context is None)
    ):
        return "Auto-Engineering Worker 终态观察未记录：owner session 或 Action 不匹配"
    worker = _worker_for_target(
        workers,
        root,
        agent_id,
        action_message_id=action_message_id,
    )
    if worker is None:
        return "Auto-Engineering Worker 终态观察未记录：agent id 无法唯一绑定"
    if not record_subagent_stop_observation(
        root,
        platform=HostPlatform.CODEX.value,
        session_id=session_id,
        action_message_id=action_message_id,
        worker=worker,
        native_worker_handle=agent_id,
    ):
        return "Auto-Engineering Worker 终态观察未记录：身份校验或持久化失败"
    # wait 可能只回传状态。仅保存仍归当前租约、可唯一绑定的原始终态正文。
    message = payload.get("last_assistant_message")
    if lease is not None and isinstance(message, str) and message.strip():
        try:
            raw = message.encode("utf-8")
            body = json_mapping(raw)
            if (
                body is not None
                and body.get("worker_id") == worker.get("worker_id")
                and body.get("status") == "completed"
                and isinstance(body.get("payload"), Mapping)
                and isinstance(body.get("summary"), str)
            ):
                store = HostRunLeaseStore(root)
                with exclusive_file_lock(store.path):
                    if store.load() != lease or not _write_native_bytes(root, worker, raw):
                        return "子任务终态已记录，原始结果未能绑定，保留当前任务"
        except (OSError, ValueError):
            return "子任务终态已记录，原始结果保存失败，保留当前任务"
    return "Auto-Engineering Worker 终态观察已固化"
