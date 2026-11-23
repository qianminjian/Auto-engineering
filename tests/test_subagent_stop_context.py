"""SubagentStop 在宿主 lease 清理后的严格身份重建测试。"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from auto_engineering.host import HostPlatform
from auto_engineering.host.subagent_stop_observation import (
    record_subagent_stop_observation,
    stopped_owner_worker_context,
)


class _EventStore:
    def __init__(self, _path: Path, *, read_only: bool) -> None:
        assert read_only is True
        self.project_root = _path.parent.parent

    def __enter__(self) -> _EventStore:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def unfinished_threads(self) -> list[str]:
        return ["thread-1"]

    def load_action_snapshot(self, thread_id: str) -> dict[str, object]:
        assert thread_id == "thread-1"
        return {
            "thread_id": "thread-1",
            "message_id": "action-1",
            "project_root": str(self.project_root.resolve()),
            "runtime_vector": {"engine_build_id": "build-1"},
            "spawn": {"invocations": []},
        }

    def load_recovery_bundle(
        self, thread_id: str,
    ) -> tuple[object, dict[str, object]]:
        return object(), self.load_action_snapshot(thread_id)


def test_stopped_owner_context_requires_unique_canonical_action_and_exact_report(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host.stop_report import HostStopReportStore

    monkeypatch.setattr(
        "auto_engineering.loop.event_store.SQLiteEventStore", _EventStore,
    )
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_runtime.worker_templates_for_action",
        lambda *_args, **_kwargs: [{
            "worker_id": "developer-0",
            "execution_generation": 2,
            "fencing_token": "a" * 64,
        }],
    )
    reports = HostStopReportStore(tmp_path)
    monkeypatch.setattr(
        reports,
        "latest_generation_for_action",
        lambda **_: 2,
    )
    proof_calls: list[dict[str, object]] = []

    def prove(**kwargs: object) -> bool:
        proof_calls.append(kwargs)
        return True

    monkeypatch.setattr(reports, "owner_termination_proven_for_action", prove)
    monkeypatch.setattr(
        "auto_engineering.host.stop_report.HostStopReportStore",
        lambda _root: reports,
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: None,
    )
    (tmp_path / ".ae-state").mkdir()
    (tmp_path / ".ae-state/events.db").touch()
    context = stopped_owner_worker_context(
        tmp_path,
        platform=HostPlatform.CODEX,
        owner_session_id="old-session",
    )

    assert context is not None
    assert context.thread_id == "thread-1"
    assert context.action_message_id == "action-1"
    assert context.build_id == "build-1"
    assert context.execution_generation == 2
    assert context.workers[0]["worker_id"] == "developer-0"
    assert proof_calls[0]["current_session_id"] is None
    assert proof_calls[0]["expected_owner_session_id"] == "old-session"
    assert proof_calls[0]["expected_platform"] == "codex"


def test_stopped_owner_context_fails_closed_on_multiple_active_threads(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host.stop_report import HostStopReportStore

    class AmbiguousEventStore(_EventStore):
        def unfinished_threads(self) -> list[str]:
            return ["thread-1", "thread-2"]

    monkeypatch.setattr(
        "auto_engineering.loop.event_store.SQLiteEventStore", AmbiguousEventStore,
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: None,
    )
    reports = HostStopReportStore(tmp_path)
    monkeypatch.setattr(
        reports,
        "latest_generation_for_action",
        lambda **_: (_ for _ in ()).throw(AssertionError("must fail before reports")),
    )
    monkeypatch.setattr(
        "auto_engineering.host.stop_report.HostStopReportStore",
        lambda _root: reports,
    )
    (tmp_path / ".ae-state").mkdir()
    (tmp_path / ".ae-state/events.db").touch()

    assert stopped_owner_worker_context(
        tmp_path,
        platform=HostPlatform.CLAUDE_CODE,
        owner_session_id="old-session",
    ) is None


def test_stopped_owner_context_fails_closed_on_sqlite_read_error(
    tmp_path: Path, monkeypatch,
) -> None:
    class UnreadableEventStore(_EventStore):
        def unfinished_threads(self) -> list[str]:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(
        "auto_engineering.loop.event_store.SQLiteEventStore", UnreadableEventStore,
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: None,
    )
    (tmp_path / ".ae-state").mkdir()
    (tmp_path / ".ae-state/events.db").touch()

    assert stopped_owner_worker_context(
        tmp_path,
        platform=HostPlatform.CODEX,
        owner_session_id="old-session",
    ) is None


def test_subagent_stop_does_not_write_old_action_worker_under_rotated_lease(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        fencing_token_for,
    )

    current_lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-new",
        platform=HostPlatform.CODEX.value,
        host_session_id="same-session",
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-new", "same-session", 1),
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: current_lease,
    )
    old_action_worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": worker_fencing_token(
            "action-old", "developer-0", 1,
        ),
    }

    assert not record_subagent_stop_observation(
        tmp_path,
        platform=HostPlatform.CODEX.value,
        session_id="same-session",
        action_message_id="action-old",
        worker=old_action_worker,
        native_worker_handle="stale-agent-id",
    )
    assert not (tmp_path / ".ae-state/host-runtime/worker-observations").exists()


def test_subagent_stop_holds_lease_lock_while_committing_observation(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        fencing_token_for,
    )
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    session_id = "session-1"
    lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform=HostPlatform.CODEX.value,
        host_session_id=session_id,
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: lease,
    )
    lock_held = False
    saves: list[object] = []

    @contextmanager
    def track_lease_lock(target: Path):
        nonlocal lock_held
        assert target == HostRunLeaseStore(tmp_path).path
        lock_held = True
        try:
            yield
        finally:
            lock_held = False

    def assert_locked_save(_store: WorkerObservationStore, record: object) -> Path:
        assert lock_held
        saves.append(record)
        return tmp_path / "observation.json"

    monkeypatch.setattr(
        "auto_engineering.host.lease_lock.exclusive_file_lock",
        track_lease_lock,
    )
    monkeypatch.setattr(WorkerObservationStore, "save", assert_locked_save)
    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": worker_fencing_token("action-1", "developer-0", 1),
    }

    assert record_subagent_stop_observation(
        tmp_path,
        platform=HostPlatform.CODEX.value,
        session_id=session_id,
        action_message_id="action-1",
        worker=worker,
        native_worker_handle="agent-1",
    )
    assert len(saves) == 1
    assert not lock_held
