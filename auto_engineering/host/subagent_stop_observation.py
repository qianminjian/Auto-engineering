"""把原生 SubagentStop 回执写入 Action-scoped Worker observation。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from auto_engineering.host import HostPlatform
from auto_engineering.host.native_launch_messages import NativeLaunchGuardError
from auto_engineering.host.worker_native_result_parser import load_native_worker_json
from auto_engineering.host.worker_observation import (
    WorkerObservationRecord,
    observation_relative_path,
)
from auto_engineering.host.worker_observation_store import WorkerObservationStore


@dataclass(frozen=True, slots=True)
class StoppedOwnerWorkerContext:
    """由活动 EventStore Action 与匹配 SessionEnd Stop Report 重建的上下文。"""

    thread_id: str
    action_message_id: str
    build_id: str
    execution_generation: int
    workers: tuple[Mapping[str, object], ...]


def stopped_owner_worker_context(
    project_root: Path,
    *,
    platform: HostPlatform,
    owner_session_id: str,
) -> StoppedOwnerWorkerContext | None:
    """租约已清时，只从唯一活动 Action 和精确 Stop Report 恢复模板。"""

    from auto_engineering.host.native_launch_runtime import (
        worker_templates_for_action,
    )
    from auto_engineering.host.runtime_driver import (
        HostRunLeaseStore,
        host_build_id_from_action,
    )
    from auto_engineering.host.stop_report import HostStopReportStore
    from auto_engineering.loop.event_store import SQLiteEventStore

    root = project_root.resolve()
    events_path = root / ".ae-state" / "events.db"
    if not owner_session_id or not events_path.is_file():
        return None
    try:
        # 新 owner 若已建立租约，旧 SubagentStop 不得写入其运行态。
        if HostRunLeaseStore(root).load() is not None:
            return None
        with SQLiteEventStore(events_path, read_only=True) as events:
            thread_ids = events.unfinished_threads()
            if len(thread_ids) != 1:
                return None
            thread_id = thread_ids[0]
            _, action = events.load_recovery_bundle(thread_id)
        if (
            not isinstance(action, Mapping)
            or action.get("thread_id") != thread_id
            or action.get("project_root") != str(root)
        ):
            return None
        action_message_id = action.get("message_id")
        build_id = host_build_id_from_action(action)
        if not isinstance(action_message_id, str) or build_id is None:
            return None
        reports = HostStopReportStore(root)
        generation = reports.latest_generation_for_action(
            thread_id=thread_id,
            action_message_id=action_message_id,
        )
        if generation is None or not reports.owner_termination_proven_for_action(
            thread_id=thread_id,
            action_message_id=action_message_id,
            execution_generation=generation,
            current_session_id=None,
            expected_owner_session_id=owner_session_id,
            expected_build_id=build_id,
            expected_platform=platform.value,
        ):
            return None
        workers = worker_templates_for_action(
            action,
            platform=platform,
            execution_generation=generation,
        )
        if not workers:
            return None
    except (
        NativeLaunchGuardError,
        OSError,
        RuntimeError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ):
        return None
    return StoppedOwnerWorkerContext(
        thread_id=thread_id,
        action_message_id=action_message_id,
        build_id=build_id,
        execution_generation=generation,
        workers=tuple(workers),
    )


def worker_observation_matches_handle(
    project_root: Path,
    *,
    action_message_id: str,
    worker: Mapping[str, object],
    native_worker_handle: str,
) -> bool:
    """只在身份完整且 Action/代际/围栏匹配时认领已记录的 native handle。"""

    identity = _worker_identity(action_message_id, worker)
    if identity is None:
        return False
    path = project_root.resolve() / observation_relative_path(
        action_message_id, identity[0], identity[1],
    )
    try:
        value = load_native_worker_json(path.read_text(encoding="utf-8"))
        if not isinstance(value, Mapping):
            return False
        record = WorkerObservationRecord.from_dict(value)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        return False
    return (
        record.action_message_id == action_message_id
        and record.worker_id == identity[0]
        and record.execution_generation == identity[1]
        and record.fencing_token == identity[2]
        and record.native_worker_handle == native_worker_handle
    )


def record_subagent_stop_observation(
    project_root: Path,
    *,
    platform: str,
    session_id: str,
    action_message_id: str,
    worker: Mapping[str, object],
    native_worker_handle: str,
) -> bool:
    """Record lifecycle completion only; never create a business outcome."""

    from auto_engineering.host.lease_lock import exclusive_file_lock
    from auto_engineering.host.runtime_driver import HostRunLeaseStore

    root = project_root.resolve()
    identity = _worker_identity_from_worker(worker)
    if (
        identity is None
        or not action_message_id
        or not session_id
        or not native_worker_handle
    ):
        return False
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token

    if identity[2] != worker_fencing_token(
        action_message_id, identity[0], identity[1],
    ):
        return False
    lease_store = HostRunLeaseStore(root)
    try:
        # 与 lease save/clear 使用同一把进程间锁，保证身份校验与回执提交
        # 之间不会插入另一 session 的租约轮换。
        with exclusive_file_lock(lease_store.path):
            lease = lease_store.load()
            host_fencing_token = lease.fencing_token if lease is not None else None
            if lease is None:
                context = stopped_owner_worker_context(
                    root,
                    platform=HostPlatform(platform),
                    owner_session_id=session_id,
                )
                if (
                    context is None
                    or context.action_message_id != action_message_id
                    or context.execution_generation != identity[1]
                    or not any(
                        item.get("worker_id") == identity[0]
                        and item.get("fencing_token") == identity[2]
                        for item in context.workers
                    )
                ):
                    return False
            elif (
                lease.disposition != "CONTINUE"
                or lease.platform != platform
                or lease.host_session_id != session_id
                or lease.action_message_id != action_message_id
                or lease.execution_generation != identity[1]
            ):
                return False
            path = root / observation_relative_path(
                action_message_id, identity[0], identity[1],
            )
            previous: WorkerObservationRecord | None = None
            if path.exists():
                value = load_native_worker_json(path.read_text(encoding="utf-8"))
                if not isinstance(value, Mapping):
                    return False
                previous = WorkerObservationRecord.from_dict(value)
                if (
                    previous.action_message_id != action_message_id
                    or previous.worker_id != identity[0]
                    or previous.execution_generation != identity[1]
                    or previous.fencing_token != identity[2]
                    or previous.native_worker_handle not in {None, native_worker_handle}
                ):
                    return False
                if previous.native_status in {
                    "completed", "failed", "cancelled", "timed_out",
                }:
                    return (
                        previous.native_status == "completed"
                        and previous.owner_known
                        and previous.native_worker_handle == native_worker_handle
                    )
            record = WorkerObservationRecord(
                schema_version="1.1" if host_fencing_token else "1.0",
                action_message_id=action_message_id,
                worker_id=identity[0],
                execution_generation=identity[1],
                fencing_token=identity[2],
                observed_at=datetime.now(UTC).isoformat(),
                native_status="completed",
                wait_attempt=previous.wait_attempt if previous is not None else 0,
                owner_known=True,
                native_worker_handle=native_worker_handle,
                host_fencing_token=host_fencing_token,
            )
            WorkerObservationStore(root).save(record)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        return False
    return True


def _worker_identity_from_worker(
    worker: Mapping[str, object],
) -> tuple[str, int, str] | None:
    worker_id = worker.get("worker_id")
    generation = worker.get("execution_generation")
    fencing_token = worker.get("fencing_token")
    if (
        not isinstance(worker_id, str)
        or not isinstance(generation, int)
        or isinstance(generation, bool)
        or not isinstance(fencing_token, str)
    ):
        return None
    return worker_id, generation, fencing_token


def _worker_identity(
    action_message_id: str,
    worker: Mapping[str, object],
) -> tuple[str, int, str] | None:
    if not action_message_id:
        return None
    return _worker_identity_from_worker(worker)


__all__ = [
    "record_subagent_stop_observation",
    "stopped_owner_worker_context",
    "worker_observation_matches_handle",
]
