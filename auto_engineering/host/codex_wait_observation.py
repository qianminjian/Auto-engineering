"""Codex wait 的 bounded observation 持久化。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from auto_engineering.host.worker_native_result_parser import load_native_worker_json


def _observation_record(project_root: Path, action_id: str, worker: Mapping[str, object]):
    from auto_engineering.host.runtime_driver import HostRunLeaseStore
    from auto_engineering.host.worker_observation import (
        WorkerObservationRecord,
        observation_relative_path,
    )

    generation = worker.get("execution_generation")
    worker_id = worker.get("worker_id")
    fencing_token = worker.get("fencing_token")
    if (
        not isinstance(generation, int) or isinstance(generation, bool)
        or not isinstance(worker_id, str) or not isinstance(fencing_token, str)
    ):
        raise ValueError("worker identity missing")
    path = project_root / observation_relative_path(action_id, worker_id, generation)
    if not path.exists():
        return None
    raw = load_native_worker_json(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("worker observation must be a JSON object")
    previous = WorkerObservationRecord.from_dict(raw)
    lease = HostRunLeaseStore(project_root).load()
    if (
        lease is None
        or lease.disposition != "CONTINUE"
        or lease.action_message_id != action_id
        or lease.execution_generation != generation
        or previous.action_message_id != action_id
        or previous.worker_id != worker_id
        or previous.execution_generation != generation
        or previous.fencing_token != fencing_token
        or previous.host_fencing_token != lease.fencing_token
    ):
        raise ValueError("worker observation identity mismatch")
    return previous


def desktop_wait_targets(
    root: Path, workers: list[Mapping[str, object]], *, pending: bool,
) -> list[str]:
    """桌面无目标等待只绑定单个已确认的当前子任务。"""
    from auto_engineering.host.runtime_driver import HostRunLeaseStore

    if len(workers) != 1:
        return []
    try:
        lease = HostRunLeaseStore(root).load()
        if lease is None:
            return []
        record = _observation_record(root, lease.action_message_id, workers[0])
    except (OSError, TypeError, ValueError):
        return []
    if record is None or not record.owner_known:
        return []
    handle = record.native_worker_handle
    if (
        record.native_status != ("wait_pending" if pending else "running")
        or not handle or not handle.startswith("/root/") or handle.count("/") != 2
    ):
        return []
    return [handle]


def reserve_codex_wait_intents(
    project_root: Path,
    workers: list[Mapping[str, object]],
    *,
    targets: list[str],
    action_id: str,
) -> tuple[bool, str]:
    """在原生 wait 前为每个目标原子预留同 Action 的观察次数。"""
    from auto_engineering.host.runtime_driver import HostRunLeaseStore
    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    selected: list[tuple[Mapping[str, object], str]] = []
    for target in targets:
        matches = [worker for worker in workers if _worker_matches_target(
            project_root, worker, target,
        )]
        if len(matches) != 1:
            return False, "wait target 无法唯一绑定当前 Worker"
        selected.append((matches[0], target))
    if len({str(item[0].get("worker_id")) for item in selected}) != len(selected):
        return False, "wait target 重复绑定同一 Worker"

    store = WorkerObservationStore(project_root)
    records = []
    try:
        lease = HostRunLeaseStore(project_root).load()
        if (
            lease is None
            or lease.disposition != "CONTINUE"
            or lease.action_message_id != action_id
        ):
            return False, "当前 Action 租约不可用"
        for worker, target in selected:
            previous = _observation_record(project_root, action_id, worker)
            contract = worker.get("worker_observation")
            max_waits = contract.get("max_waits", 3) if isinstance(contract, Mapping) else None
            attempt = 0 if previous is None else previous.wait_attempt
            if (
                previous is not None
                and previous.native_worker_handle not in {None, target}
            ):
                return False, "wait target 与已有 Worker handle 不匹配"
            if (
                previous is not None and previous.native_status == "wait_pending"
            ):
                return False, "上一次 wait 观察未固化，必须先恢复 Worker 所有权"
            if previous is not None and previous.native_status in {
                "completed", "failed", "cancelled", "timed_out", "unknown",
            }:
                return False, "Worker 已终态或所有权不确定，禁止再次 wait"
            if (
                not isinstance(max_waits, int)
                or isinstance(max_waits, bool)
                or attempt >= max_waits
            ):
                return False, "Worker wait 预算已耗尽"
            generation = worker.get("execution_generation")
            worker_id = worker.get("worker_id")
            fencing_token = worker.get("fencing_token")
            if not isinstance(generation, int) or not isinstance(worker_id, str) or not isinstance(fencing_token, str):
                return False, "Worker 代际身份不完整"
            if lease.execution_generation != generation:
                return False, "当前 Action 租约代际不匹配"
            records.append(WorkerObservationRecord(
                schema_version="1.1", action_message_id=action_id,
                worker_id=worker_id, execution_generation=generation,
                fencing_token=fencing_token, observed_at=datetime.now(UTC).isoformat(),
                native_status="wait_pending", wait_attempt=attempt + 1,
                owner_known=True, native_worker_handle=target,
                host_fencing_token=lease.fencing_token,
            ))
        for record in records:
            store.save(record)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False, "wait 预算未能固化"
    return True, ""


def _worker_matches_target(
    project_root: Path, worker: Mapping[str, object], target: str,
) -> bool:
    from auto_engineering.host.codex_hooks import _native_ids, _resolve_path
    from auto_engineering.host.subagent_stop_observation import (
        worker_observation_matches_handle,
    )

    path = _resolve_path(project_root, worker.get("native_result_path"))
    if path is not None and path.is_file():
        try:
            if target in _native_ids(path.read_bytes()):
                return True
        except OSError:
            return False
    if worker.get("native_worker_handle") == target:
        return True
    from auto_engineering.host.runtime_driver import HostRunLeaseStore

    try:
        lease = HostRunLeaseStore(project_root).load()
    except (OSError, TypeError, ValueError):
        return False
    return lease is not None and worker_observation_matches_handle(
        project_root,
        action_message_id=lease.action_message_id,
        worker=worker,
        native_worker_handle=target,
    )


def record_codex_spawn_observation(
    project_root: Path,
    worker: Mapping[str, object] | None,
    *,
    native_worker_handle: str,
) -> bool:
    """将 spawn 返回的句柄存入 Action 观察，不占用最终结果路径。"""

    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.lease_lock import exclusive_file_lock
    from auto_engineering.host.runtime_driver import HostRunLeaseStore
    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    if worker is None or not native_worker_handle:
        return False
    generation = worker.get("execution_generation")
    worker_id = worker.get("worker_id")
    fencing_token = worker.get("fencing_token")
    if (
        not isinstance(generation, int)
        or isinstance(generation, bool)
        or not isinstance(worker_id, str)
        or not isinstance(fencing_token, str)
    ):
        return False

    lease_store = HostRunLeaseStore(project_root)
    try:
        with exclusive_file_lock(lease_store.path):
            lease = lease_store.load()
            if (
                lease is None
                or lease.disposition != "CONTINUE"
                or lease.execution_generation != generation
                or fencing_token != worker_fencing_token(
                    lease.action_message_id, worker_id, generation,
                )
            ):
                return False
            previous = _observation_record(
                project_root, lease.action_message_id, worker,
            )
            if previous is not None:
                return (
                    previous.native_status == "running"
                    and previous.wait_attempt == 0
                    and previous.owner_known
                    and previous.native_worker_handle == native_worker_handle
                )
            record = WorkerObservationRecord(
                schema_version="1.1",
                action_message_id=lease.action_message_id,
                worker_id=worker_id,
                execution_generation=generation,
                fencing_token=fencing_token,
                observed_at=datetime.now(UTC).isoformat(),
                native_status="running",
                wait_attempt=0,
                owner_known=True,
                native_worker_handle=native_worker_handle,
                host_fencing_token=lease.fencing_token,
            )
            WorkerObservationStore(project_root).save(record)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False
    return True


def record_codex_wait_observation(
    project_root: Path,
    worker: Mapping[str, object] | None,
    *,
    target_id: str,
    native_status: str,
) -> tuple[bool, str]:
    """把 wait 的宿主观察事实写入当前 Action-scoped 诊断文件。"""

    if worker is None:
        return False, ""
    from auto_engineering.host.runtime_driver import HostRunLeaseStore
    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    try:
        lease = HostRunLeaseStore(project_root).load()
        generation = worker.get("execution_generation")
        fencing_token = worker.get("fencing_token")
        worker_id = worker.get("worker_id")
        if (
            lease is None
            or lease.disposition != "CONTINUE"
            or not isinstance(generation, int)
            or isinstance(generation, bool)
            or not isinstance(fencing_token, str)
            or not isinstance(worker_id, str)
            or lease.execution_generation != generation
        ):
            return False, ""
        pending = _observation_record(project_root, lease.action_message_id, worker)
        if (
            pending is None
            or pending.native_status != "wait_pending"
            or pending.native_worker_handle != target_id
        ):
            return False, ""
        attempt = pending.wait_attempt
        # wait 次数耗尽只是观察预算耗尽，不是 Worker 已超时。只有原生 API
        # 明确返回 timed_out，或后续 owner 探测/取消形成终态事实，才允许
        # 写入 timed_out；否则必须进入所有权不确定分支并阻止并发重跑。
        status = "unknown" if native_status == "running" and attempt >= 3 else native_status
        record = WorkerObservationRecord(
            schema_version="1.1",
            action_message_id=lease.action_message_id,
            worker_id=worker_id,
            execution_generation=generation,
            fencing_token=fencing_token,
            observed_at=datetime.now(UTC).isoformat(),
            native_status=status,
            wait_attempt=attempt,
            owner_known=status != "unknown",
            native_worker_handle=target_id,
            host_fencing_token=lease.fencing_token,
        )
        WorkerObservationStore(project_root).save(record)
        return True, status
    except (OSError, TypeError, ValueError):
        return False, ""


__all__ = [
    "record_codex_wait_observation", "reserve_codex_wait_intents",
]
