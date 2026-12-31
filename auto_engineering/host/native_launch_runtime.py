"""原生 Guard 读取当前 lease 与 Action 的运行态事实。"""

from __future__ import annotations

import json
import shlex
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path

from auto_engineering.host import HostPlatform
from auto_engineering.host.native_launch_messages import NativeLaunchGuardError


def worker_templates_for_action(
    action: Mapping[str, object],
    *,
    platform: HostPlatform,
    execution_generation: int,
) -> list[Mapping[str, object]]:
    """把同一 Canonical Action 映射为宿主 Worker 模板，不读取 lease。"""

    from auto_engineering.host.adapters import adapter_for

    if (
        not isinstance(execution_generation, int)
        or isinstance(execution_generation, bool)
        or execution_generation < 1
    ):
        raise NativeLaunchGuardError("NATIVE_WORKER_GENERATION_INVALID")
    bound_action = dict(action)
    bound_action["execution_generation"] = execution_generation
    adapter = adapter_for(platform)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    try:
        mapped = adapter.map_action(bound_action, profile=profile).payload
    except (OSError, TypeError, ValueError) as exc:
        raise NativeLaunchGuardError("NATIVE_ACTIVE_ACTION_INVALID") from exc
    host_execution = mapped.get("host_execution")
    if not isinstance(host_execution, Mapping):
        raise NativeLaunchGuardError("NATIVE_WORKER_TEMPLATE_UNAVAILABLE")
    if "workers" not in host_execution:
        return []
    workers = host_execution.get("workers")
    if not isinstance(workers, list) or not all(
        isinstance(item, Mapping) for item in workers
    ):
        raise NativeLaunchGuardError("NATIVE_WORKER_TEMPLATE_UNAVAILABLE")
    observation = host_execution.get("worker_observation")
    if isinstance(observation, Mapping):
        return [
            {**dict(item), "worker_observation": dict(observation)}
            for item in workers
        ]
    return workers


def active_native_workers(
    *,
    project_root: Path,
    platform: HostPlatform,
) -> list[Mapping[str, object]] | None:
    """读取当前租约绑定 Action 的宿主 Worker 模板。"""

    from auto_engineering.host.runtime_driver import HostRunLeaseError, HostRunLeaseStore
    from auto_engineering.loop.event_store import SQLiteEventStore

    try:
        lease = HostRunLeaseStore(project_root).load()
    except HostRunLeaseError as exc:
        raise NativeLaunchGuardError(str(exc)) from exc
    if lease is None or lease.disposition != "CONTINUE":
        return None
    if lease.platform != platform.value:
        raise NativeLaunchGuardError("NATIVE_HOST_PLATFORM_MISMATCH")
    events_path = project_root.resolve() / ".ae-state" / "events.db"
    if not events_path.is_file():
        raise NativeLaunchGuardError("NATIVE_ACTIVE_ACTION_UNAVAILABLE")
    events = None
    try:
        events = SQLiteEventStore(events_path)
        action = events.load_action_snapshot(lease.thread_id)
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        raise NativeLaunchGuardError(
            "NATIVE_ACTIVE_ACTION_UNAVAILABLE"
        ) from exc
    finally:
        if events is not None:
            events.close()
    if not isinstance(action, Mapping) or action.get("message_id") != lease.action_message_id:
        raise NativeLaunchGuardError("NATIVE_ACTIVE_ACTION_MISMATCH")
    if action.get("project_root") != str(project_root.resolve()):
        raise NativeLaunchGuardError("NATIVE_PROJECT_ROOT_MISMATCH")
    try:
        workers = worker_templates_for_action(
            action,
            platform=platform,
            execution_generation=lease.execution_generation,
        )
        from auto_engineering.host.worker_observation import (
            WorkerObservationContractError,
            WorkerObservationRecord,
            observation_relative_path,
        )

        root = project_root.resolve()
        bound_workers: list[Mapping[str, object]] = []
        for worker in workers:
            worker_id = worker.get("worker_id")
            if not isinstance(worker_id, str) or not worker_id:
                raise NativeLaunchGuardError("NATIVE_WORKER_TEMPLATE_UNAVAILABLE")
            expected_relative = observation_relative_path(
                lease.action_message_id,
                worker_id,
                lease.execution_generation,
            )
            supplied_path = worker.get("observation_path")
            if supplied_path is None:
                bound_workers.append(worker)
                continue
            if not isinstance(supplied_path, str) or not supplied_path:
                raise NativeLaunchGuardError("NATIVE_WORKER_OBSERVATION_INVALID")
            candidate = Path(supplied_path)
            expected_path = root / expected_relative
            resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
            if resolved != expected_path.resolve() or root not in resolved.parents:
                raise NativeLaunchGuardError("NATIVE_WORKER_OBSERVATION_INVALID")
            try:
                raw = json.loads(resolved.read_text(encoding="utf-8"))
            except FileNotFoundError:
                bound_workers.append(
                    {**dict(worker), "native_worker_handle": None,
                     "native_worker_status": None}
                )
                continue
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise NativeLaunchGuardError(
                    "NATIVE_WORKER_OBSERVATION_INVALID"
                ) from exc
            try:
                if not isinstance(raw, Mapping):
                    raise WorkerObservationContractError(
                        "WORKER_OBSERVATION_RECORD_INVALID"
                    )
                record = WorkerObservationRecord.from_dict(raw)
            except (TypeError, ValueError) as exc:
                raise NativeLaunchGuardError(
                    "NATIVE_WORKER_OBSERVATION_INVALID"
                ) from exc
            if (
                record.action_message_id != lease.action_message_id
                or record.worker_id != worker_id
                or record.execution_generation != lease.execution_generation
                or record.fencing_token != worker.get("fencing_token")
            ):
                raise NativeLaunchGuardError("NATIVE_WORKER_OBSERVATION_MISMATCH")
            bound_workers.append(
                {
                    **dict(worker),
                    "native_worker_handle": record.native_worker_handle,
                    "native_worker_status": record.native_status,
                }
            )
        return bound_workers
    except NativeLaunchGuardError:
        raise


def reject_repeated_worker_spawn(
    *,
    tool_name: str,
    tool_input: Mapping[str, object],
    workers: Sequence[Mapping[str, object]],
    project_root: Path,
    platform: HostPlatform,
) -> None:
    """已有本轮原生证据时，禁止重启同一 Worker 并覆盖其绑定路径。"""

    from auto_engineering.host.native_launch_contract_policy import (
        _PROMPT_FIELDS,
        _SPAWN_TOOLS,
        claude_launch_contract_matches,
    )

    if tool_name not in _SPAWN_TOOLS.get(platform.value, set()):
        return
    prompt = next(
        (
            tool_input.get(field)
            for field in _PROMPT_FIELDS
            if isinstance(tool_input.get(field), str)
        ),
        None,
    )
    if not isinstance(prompt, str):
        return
    root = project_root.resolve()
    for worker in workers:
        expected = worker.get("native_launch_prompt")
        matches = isinstance(expected, str) and (
            prompt == expected
            or (
                platform is HostPlatform.CLAUDE_CODE
                and claude_launch_contract_matches(prompt, expected)
            )
        )
        if not matches:
            continue
        for field in ("native_result_path", "observation_path"):
            reference = worker.get(field)
            if not isinstance(reference, str) or not reference:
                continue
            candidate = Path(reference)
            try:
                target = (
                    candidate if candidate.is_absolute() else root / candidate
                ).resolve()
            except (OSError, RuntimeError) as exc:
                raise NativeLaunchGuardError(
                    "NATIVE_WORKER_EVIDENCE_PATH_INVALID"
                ) from exc
            if root not in target.parents:
                raise NativeLaunchGuardError("NATIVE_WORKER_EVIDENCE_PATH_INVALID")
            try:
                target.stat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise NativeLaunchGuardError(
                    "NATIVE_WORKER_EVIDENCE_PATH_INVALID"
                ) from exc
            raise NativeLaunchGuardError("NATIVE_WORKER_ALREADY_STARTED")
        return


def reject_irreparable_action_drive(
    *,
    tool_name: str,
    tool_input: Mapping[str, object],
    project_root: Path,
    platform: HostPlatform,
) -> None:
    """OutcomeJournal 不可修后，拒绝继续驱动同一 Action。"""

    if tool_name not in {"Bash", "shell", "command_execution", "exec_command"}:
        return
    command = tool_input.get("command", tool_input.get("cmd"))
    if not isinstance(command, str):
        return
    try:
        tokens = shlex.split(command)
    except ValueError as exc:
        if any(flag in command for flag in ("--finalize-result", "--validate-result", "--tick", "--resume")):
            raise NativeLaunchGuardError("NATIVE_RESULT_REPAIR_STATE_INVALID") from exc
        return
    if not any(
        token == "dev-loop" or Path(token).name == "ae-run"
        for token in tokens
    ):
        return
    if not any(
        flag in tokens
        for flag in ("--finalize-result", "--validate-result", "--tick", "--resume")
    ):
        return

    from auto_engineering.host.outcome_journal import OutcomeJournal
    from auto_engineering.host.runtime_driver import HostRunLeaseError, HostRunLeaseStore

    try:
        lease = HostRunLeaseStore(project_root).load()
        if (
            lease is None
            or lease.platform != platform.value
            or lease.disposition != "CONTINUE"
        ):
            return
        if "--tick" in tokens:
            for index, token in enumerate(tokens):
                if token == "--result" and index + 1 < len(tokens):
                    value = tokens[index + 1]
                elif token.startswith("--result="):
                    value = token.partition("=")[2]
                else:
                    continue
                path = Path(value)
                if path.name in {"outcomes.json", "coordinator-result.json"} and (
                    ".ae-state" in path.parts or len(path.parts) == 1
                ):
                    raise NativeLaunchGuardError("NATIVE_SUBMIT_INTERMEDIATE")
        record = OutcomeJournal(project_root).load(lease.action_message_id)
    except NativeLaunchGuardError:
        raise
    except (HostRunLeaseError, OSError, TypeError, ValueError) as exc:
        raise NativeLaunchGuardError("NATIVE_RESULT_REPAIR_STATE_INVALID") from exc
    if (
        isinstance(record, Mapping)
        and record.get("status") in {"rejected", "assembly_rejected"}
        and record.get("repairable") is False
    ):
        raise NativeLaunchGuardError("NATIVE_RESULT_REPAIR_EXHAUSTED")


def spawn_action_requires_lease(project_root: Path) -> bool:
    """判断无 lease 时是否仍有未恢复的 EventStore Worker Action。"""

    events_path = project_root.resolve() / ".ae-state" / "events.db"
    if not events_path.is_file():
        return False
    from auto_engineering.loop.event_store import SQLiteEventStore

    events = None
    try:
        events = SQLiteEventStore(events_path)
        unfinished = [str(thread_id) for thread_id in events.unfinished_threads()]
        if len(unfinished) > 1:
            # 多个未终态 thread 时必须阻止无 lease 的新 Worker，避免把
            # 项目级状态歧义误判为“没有需要恢复的 Action”。
            return True
        if not unfinished:
            return False
        thread_id = unfinished[0]
        if not isinstance(thread_id, str) or not thread_id:
            return True
        action = events.load_action_snapshot(thread_id)
        if not isinstance(action, Mapping):
            return True
        if action.get("project_root") != str(project_root.resolve()):
            return True
        host_execution = action.get("host_execution")
        workers = (
            host_execution.get("workers")
            if isinstance(host_execution, Mapping)
            else None
        )
        # 无 lease 时只要仍有未终态 Action，就禁止新的原生 Worker
        # 调用；即使当前 Action 不是 Worker Action，也不能让宿主绕过
        # Core 的 execution_control 私自 spawn 第二条执行路径。
        return (isinstance(workers, list) and bool(workers)) or workers is None
    except (OSError, sqlite3.Error, TypeError, ValueError):
        # 状态不确定不是“没有需要恢复的 Action”。这是宿主边界的
        # fail-closed 分支，由调用方统一映射为稳定协议错误。
        return True
    finally:
        if events is not None:
            events.close()


__all__ = [
    "active_native_workers",
    "reject_repeated_worker_spawn",
    "spawn_action_requires_lease",
]
