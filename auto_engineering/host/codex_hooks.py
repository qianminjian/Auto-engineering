"""Codex Hook 原始 Worker 回包固化与有界观察。"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from auto_engineering.host import HostEvent
from auto_engineering.host.codex_event_adapter import (
    normalize_codex_event as _normalize_codex_event,
)
from auto_engineering.host.codex_native_result import (
    completed_body as _completed_body,
)
from auto_engineering.host.codex_native_result import json_mapping as _json_mapping
from auto_engineering.host.codex_native_result import (
    native_ids as _native_ids,
)
from auto_engineering.host.codex_native_result import (
    native_wait_status as _native_wait_status,
)
from auto_engineering.host.codex_native_result import (
    raw_tool_response as _raw_tool_response,
)
from auto_engineering.host.codex_wait_observation import (
    desktop_wait_targets,
)
from auto_engineering.host.codex_wait_observation import (
    record_codex_spawn_observation as _record_codex_spawn_observation,
)
from auto_engineering.host.codex_wait_observation import (
    record_codex_wait_observation as _record_codex_wait_observation,
)
from auto_engineering.host.codex_wait_observation import (
    reserve_codex_wait_intents as _reserve_codex_wait_intents,
)

_CODEX_SPAWN_TOOLS = {
    "collaboration.spawn_agent",
    "multi_agent_v1__spawn_agent",
    "spawn_agent",
}
_CODEX_WAIT_TOOLS = {
    "collaboration.wait_agent",
    "multi_agent_v1wait_agent",
    "multi_agent_v1__wait_agent",
    "wait_agent",
    "wait",
}
def normalize_codex_event(raw: Mapping[str, object]) -> HostEvent:
    """兼容导出；wire schema 的唯一实现位于 codex_event_adapter。"""

    return _normalize_codex_event(raw)


def _resolve_path(project_root: Path, relative_or_absolute: object) -> Path | None:
    if not isinstance(relative_or_absolute, str) or not relative_or_absolute:
        return None
    try:
        target = Path(relative_or_absolute)
        resolved = (target if target.is_absolute() else project_root / target).resolve()
    except (OSError, RuntimeError):
        return None
    if project_root.resolve() not in resolved.parents or resolved.name == "":
        return None
    return resolved


def _write_native_bytes(
    project_root: Path,
    worker: Mapping[str, object] | None,
    raw: bytes,
) -> bool:
    if worker is None:
        return False
    try:
        from auto_engineering.host.native_result_capture import (
            capture_bound_native_result,
        )
        from auto_engineering.host.runtime_driver import HostRunLeaseStore

        lease = HostRunLeaseStore(project_root).load()
        generation = worker.get("execution_generation")
        fencing_token = worker.get("fencing_token")
        worker_id = worker.get("worker_id")
        native_path = worker.get("native_result_path")
        if (
            lease is None
            or not isinstance(generation, int)
            or isinstance(generation, bool)
            or not isinstance(fencing_token, str)
            or not isinstance(worker_id, str)
            or not isinstance(native_path, str)
        ):
            return False
        capture_bound_native_result(
            project_root,
            action_message_id=lease.action_message_id,
            worker_id=worker_id,
            execution_generation=generation,
            fencing_token=fencing_token,
            native_result_ref=native_path,
            raw_envelope=raw,
        )
    except (OSError, TypeError, ValueError):
        return False
    return True


def _worker_for_prompt(
    workers: list[Mapping[str, object]], tool_input: Mapping[str, object],
) -> Mapping[str, object] | None:
    prompt = tool_input.get("prompt")
    if not isinstance(prompt, str):
        prompt = tool_input.get("message")
    if not isinstance(prompt, str):
        return None
    return next(
        (
            worker for worker in workers
            if worker.get("native_launch_prompt") == prompt
        ),
        None,
    )


def _target_ids(tool_input: Mapping[str, object]) -> list[str]:
    for field in ("targets", "receiver_thread_ids", "agent_ids", "thread_ids"):
        targets = tool_input.get(field)
        if isinstance(targets, list):
            return [item for item in targets if isinstance(item, str) and item]
    for field in ("target", "agent_id", "thread_id"):
        value = tool_input.get(field)
        if isinstance(value, str) and value:
            return [value]
    return []


def _worker_for_target(
    workers: list[Mapping[str, object]],
    project_root: Path,
    target_id: str,
    *,
    action_message_id: str | None = None,
) -> Mapping[str, object] | None:
    from auto_engineering.host.runtime_driver import HostRunLeaseStore
    from auto_engineering.host.subagent_stop_observation import (
        worker_observation_matches_handle,
    )

    if action_message_id is None:
        try:
            lease = HostRunLeaseStore(project_root).load()
        except (OSError, TypeError, ValueError):
            lease = None
        action_message_id = lease.action_message_id if lease is not None else None
    matches: list[Mapping[str, object]] = []
    for worker in workers:
        native_path = _resolve_path(project_root, worker.get("native_result_path"))
        matched = worker.get("native_worker_handle") == target_id
        if native_path is None or not native_path.is_file():
            raw = b""
        else:
            try:
                raw = native_path.read_bytes()
            except OSError:
                raw = b""
        matched = matched or target_id in _native_ids(raw)
        if (
            not matched
            and action_message_id is not None
            and worker_observation_matches_handle(
                project_root,
                action_message_id=action_message_id,
                worker=worker,
                native_worker_handle=target_id,
            )
        ):
            matched = True
        if matched:
            matches.append(worker)
    return matches[0] if len(matches) == 1 else None


def _capture_codex_subagent_stop(payload: Mapping[str, object]) -> str:
    from auto_engineering.host.codex_subagent_stop import capture_codex_subagent_stop

    return capture_codex_subagent_stop(payload)


def _capture_codex_post_tool(payload: Mapping[str, object]) -> str | None:
    """自动固化 Codex spawn/wait 的原始 Worker 证据。"""

    tool_name = payload.get("tool_name")
    if tool_name not in _CODEX_SPAWN_TOOLS | _CODEX_WAIT_TOOLS:
        return None
    cwd = payload.get("cwd")
    tool_input = payload.get("tool_input")
    if not isinstance(cwd, str) or not isinstance(tool_input, Mapping):
        return "Auto-Engineering 原生 Worker 证据未能固化：Hook 输入不完整"
    raw = _raw_tool_response(payload)
    if raw is None:
        return "Auto-Engineering 原生 Worker 证据未能固化：宿主未提供原始返回"
    response = _json_mapping(raw)
    if response is None:
        return "Auto-Engineering 原生 Worker 回包无效，未写入结果或观察；保留当前 Action"
    from auto_engineering.host import HostPlatform
    from auto_engineering.host.native_launch_guard import (
        NativeLaunchGuardError,
        active_native_workers,
    )

    project_root = Path(cwd).resolve()
    try:
        workers = active_native_workers(
            project_root=project_root, platform=HostPlatform.CODEX,
        )
    except (NativeLaunchGuardError, OSError, TypeError, ValueError):
        return "Auto-Engineering 原生 Worker 证据未能固化：当前 Action 不可用"
    if not workers:
        return "Auto-Engineering Hook 已安全跳过"

    if tool_name in _CODEX_SPAWN_TOOLS:
        worker = _worker_for_prompt(workers, tool_input)
        native_ids = _native_ids(raw)
        # 桌面端仅返回根任务路径。不得用显示名覆盖其他身份或推断完成。
        if "task_name" in response:
            name = tool_input.get("task_name")
            if (
                set(response) == {"task_name"}
                and isinstance(name, str) and name.strip() == name
                and name not in ("", ".", "..")
                and not any(c in name for c in ("/", "\\", "\x00"))
                and name.isprintable()
                and response["task_name"] == f"/root/{name}"
            ):
                native_ids = {f"/root/{name}"}
            else:
                native_ids = set()
        if (
            len(native_ids) != 1
            or not _record_codex_spawn_observation(
                project_root, worker,
                native_worker_handle=next(iter(native_ids), ""),
            )
        ):
            return "Auto-Engineering 原生 Worker 证据未能固化：spawn 无法绑定 Worker"
        return "Auto-Engineering 原生 Worker 启动事实已固化"

    desktop_wait = tool_name == "collaboration.wait_agent" and set(tool_input) == {"timeout_ms"}
    targets = (
        desktop_wait_targets(project_root, workers, pending=True)
        if desktop_wait else _target_ids(tool_input)
    )
    if not targets or len(set(targets)) != len(targets):
        return "Auto-Engineering 原生 Worker 证据未能固化：wait target 缺失或重复；禁止继续 wait"
    messages: list[str] = []
    for target_id in targets:
        worker = _worker_for_target(workers, project_root, target_id)
        completed = None if desktop_wait else _completed_body(raw, target_id)
        observed_native_status = (
            "running" if desktop_wait else _native_wait_status(raw, target_id, completed)
        )
        native_saved = completed is None
        if completed is not None and worker is not None:
            native_saved = _write_native_bytes(
                project_root, worker, completed.encode("utf-8"),
            )
        observed, observed_status = (False, "")
        if native_saved:
            observed, observed_status = _record_codex_wait_observation(
                project_root, worker, target_id=target_id,
                native_status=observed_native_status,
            )
        if completed is not None:
            if not native_saved:
                messages.append(f"{target_id} 完成回包无法固化；禁止再次 wait，保留当前 Action")
            elif not observed:
                messages.append(
                    f"{target_id} 原生完成正文已保留，但 wait 观察未能固化；"
                    "禁止再次 wait 或重新启动，保留当前 Action 并先恢复 Worker 所有权"
                )
            else:
                messages.append(f"{target_id} 原生完成证据已固化")
        elif not observed:
            messages.append(
                f"{target_id} 的 wait 观察未能固化；禁止再次 wait 或重新启动，"
                "保留当前 Action 并先恢复 Worker 所有权"
            )
        elif observed_status == "unknown":
            messages.append(f"{target_id} 等待预算耗尽且所有权不确定；禁止再次 wait 或重启")
        elif observed_status in {"completed", "failed", "cancelled", "timed_out"}:
            messages.append(
                f"{target_id} 原生终态为 {observed_status}；正文缺失时只能使用私有 outcome "
                "和 --native-status-only，禁止把 wait 外层包装当业务结果"
            )
        else:
            messages.append(f"{target_id} 仍在运行；仅可继续当前 Action 的有界 wait")
    return "Auto-Engineering Worker wait 观察：" + "；".join(messages)


def _reserve_codex_pre_wait(payload: Mapping[str, object], project_root: Path) -> tuple[bool, str]:
    tool_name = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if tool_name not in _CODEX_WAIT_TOOLS or not isinstance(tool_input, Mapping):
        return True, ""
    from auto_engineering.host import HostPlatform
    from auto_engineering.host.native_launch_guard import active_native_workers
    from auto_engineering.host.runtime_driver import HostRunLeaseStore
    try:
        lease = HostRunLeaseStore(project_root).load()
        workers = active_native_workers(project_root=project_root, platform=HostPlatform.CODEX)
        if lease is None or not workers:
            return False, "当前 Action/Worker 不可用"
        targets = _target_ids(tool_input)
        if tool_name == "collaboration.wait_agent" and set(tool_input) == {"timeout_ms"}:
            targets = desktop_wait_targets(project_root, workers, pending=False)
        if not targets or len(set(targets)) != len(targets):
            return False, "wait target 缺失或重复"
        return _reserve_codex_wait_intents(
            project_root, workers, targets=targets, action_id=lease.action_message_id,
        )
    except (OSError, TypeError, ValueError):
        return False, "wait 预算未能固化"


def main(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    """兼容入口；实现位于独立的 Hook dispatch 模块。"""

    from auto_engineering.host.codex_hook_dispatch import main as dispatch

    return dispatch(stdin, stdout)


if __name__ == "__main__":
    raise SystemExit(main())
