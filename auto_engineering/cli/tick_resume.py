"""dev-loop 的公开 resume 入口。"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import click

import auto_engineering.cli.host_action_runtime as host_action_runtime
from auto_engineering.cli.reinitialization_recovery import (
    resume_selected_reinitialization,
)


def run_tick_resume_impl(
    thread_id: str,
    root: Path,
    *,
    event_db_path: Path,
    required_unfinished_thread: Callable[..., str | None],
    build_injectables_fn: Callable[..., Mapping[str, Any]],
    prepare_action_for_host: Callable[..., dict[str, Any]],
    host_mapping_error_action: Callable[..., dict[str, Any]],
) -> None:
    """恢复当前 Action；已选定但未完成的重新初始化可沿旧 thread 续作。"""

    from auto_engineering.loop.event_store import SQLiteEventStore
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    events = SQLiteEventStore(event_db_path)
    try:
        active_thread = required_unfinished_thread(events)
        try:
            pending = (
                resume_selected_reinitialization(
                    root=root,
                    events=events,
                    old_thread_id=thread_id,
                    build_injectables_fn=build_injectables_fn,
                    tick_orchestrator_cls=TickOrchestrator,
                )
                if active_thread != thread_id else None
            )
            if pending is not None:
                action = events.load_action_snapshot(pending["thread_id"])
            else:
                if active_thread is None:
                    raise click.ClickException(
                        "EVENT_THREAD_NOT_ACTIVE: EventStore 没有可恢复的未终态 thread；"
                        "终态 thread 不能通过 --resume 重放，请通过 --init 创建新的运行线程"
                    )
                if active_thread != thread_id:
                    raise click.ClickException(
                        "PROJECT_THREAD_NOT_ACTIVE: --resume 的 thread 不是当前唯一"
                        f"未终态 thread；请恢复 {active_thread}"
                    )
                action = events.load_action_snapshot(thread_id)
            if action is None:
                raise ValueError(
                    "EVENT_ACTION_NOT_FOUND: EventStore 没有该 thread 的活动 Action；"
                    "请通过 --init 创建新的运行线程"
                )
            resume_platform = host_action_runtime.resume_host_platform(root, action)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        try:
            with host_action_runtime.resume_platform_scope(resume_platform):
                prepared = prepare_action_for_host(action, root)
        except ValueError as exc:
            prepared = host_mapping_error_action(action, exc)
        click.echo(json.dumps(prepared, ensure_ascii=False))
    finally:
        events.close()


__all__ = ["run_tick_resume_impl"]
