"""宿主 Worker 等待/所有权观察合同的 TDD 回归。"""

from __future__ import annotations

from pathlib import Path

import pytest


def _spawn_action(tmp_path: Path) -> dict[str, object]:
    return {
        "action": "critic",
        "stage": "critic",
        "message_id": "observation-action",
        "thread_id": "observation-thread",
        "tick": 1,
        "project_root": str(tmp_path),
        "spawn": {
            "contract_version": "1.0",
            "count": 1,
            "effort": "high",
            "parallel": False,
            "invocations": [{
                "worker_id": "critic-0",
                "role": "critic",
                "prompt_ref": ".ae-state/effects/prompt/critic.txt",
                "prompt_sha256": "a" * 64,
                "requested_effort": "high",
                "isolation": "fresh_context",
                "capabilities": {
                    "may_drive_loop": False,
                    "may_spawn_workers": False,
                },
                "receipt_path": ".ae-state/spawn-proofs/critic.json",
                "outcome_path": (
                    ".ae-state/host-runtime/worker-outcomes/critic.json"
                ),
            }],
        },
    }


@pytest.mark.parametrize(
    "action",
    [
        {"message_id": "action-1", "spawn": {}},
        {"message_id": "action-1", "spawn": {"invocations": "invalid"}},
        {"message_id": "action-1", "spawn": {"count": 1, "invocations": []}},
        {"message_id": "action-1", "spawn": {"invocations": [{}]}},
        {
            "message_id": "action-1",
            "spawn": {"invocations": [{"worker_id": ""}]},
        },
        {
            "message_id": "action-1",
            "spawn": {"invocations": [{"worker_id": "worker-1"}, {}]},
        },
        {
            "message_id": "action-1",
            "spawn": {
                "invocations": [
                    {"worker_id": "worker-1"},
                    {"worker_id": "worker-1"},
                ]
            },
        },
    ],
)
def test_malformed_worker_manifest_is_not_treated_as_no_workers(
    tmp_path: Path, action: dict[str, object]
) -> None:
    from auto_engineering.cli.host_worker_ownership import (
        WorkerManifestContractError,
        workers_without_terminal_observation,
    )

    with pytest.raises(
        WorkerManifestContractError, match="HOST_WORKER_MANIFEST_INVALID"
    ):
        workers_without_terminal_observation(action, tmp_path, 1)


def test_empty_worker_manifest_is_valid_for_zero_worker_action(
    tmp_path: Path,
) -> None:
    from auto_engineering.cli.host_worker_ownership import (
        workers_without_terminal_observation,
    )

    assert workers_without_terminal_observation(
        {"message_id": "action-1", "spawn": {"invocations": []}},
        tmp_path,
        1,
    ) == []


@pytest.mark.parametrize("case", ["valid", "cycle", "outside", "directory", "duplicate_status"])
def test_only_unambiguous_terminal_observation_with_matching_host_fence_is_accepted(
    tmp_path: Path, case: str,
) -> None:
    from auto_engineering.cli.host_worker_ownership import (
        workers_without_terminal_observation,
    )
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.worker_observation import WorkerObservationRecord, observation_path_for
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    action = {"message_id": "action-1", "spawn": {
        "count": 1, "invocations": [{"worker_id": "worker-1"}],
    }}
    record = WorkerObservationRecord(
        schema_version="1.1",
        action_message_id="action-1",
        worker_id="worker-1",
        execution_generation=1,
        fencing_token=worker_fencing_token("action-1", "worker-1", 1),
        host_fencing_token="b" * 64,
        observed_at="2026-12-07T00:00:00Z",
        native_status="failed",
        wait_attempt=1,
        owner_known=True,
        native_worker_handle="old-worker-handle",
    )

    root = tmp_path / "project"
    path = observation_path_for(root, record)
    path.parent.mkdir(parents=True)
    if case == "cycle":
        path.symlink_to(path.name)
    elif case == "directory":
        path.mkdir()
    elif case == "outside":
        path.symlink_to(WorkerObservationStore(tmp_path).save(record))
    else:
        WorkerObservationStore(root).save(record)
        if case == "duplicate_status":
            raw = path.read_text(encoding="utf-8")
            path.write_text(raw.replace("{", '{"native_status":"running",', 1), encoding="utf-8")
    assert workers_without_terminal_observation(
        action, root, 1, expected_host_fencing_token="a" * 64,
    ) == ["worker-1"]
    assert workers_without_terminal_observation(
        action, root, 1, expected_host_fencing_token="b" * 64,
    ) == ([] if case == "valid" else ["worker-1"])


@pytest.mark.parametrize(
    ("platform_name", "mode", "wait_timeout_ms", "max_waits", "heartbeat"),
    [
        ("CODEX", "native_wait", 300_000, 3, [300_000, 600_000, 900_000]),
        ("CLAUDE_CODE", "synchronous_return", 0, 0, []),
    ],
)
def test_spawn_action_exposes_one_machine_observation_policy(
    tmp_path: Path,
    platform_name: str,
    mode: str,
    wait_timeout_ms: int,
    max_waits: int,
    heartbeat: list[int],
) -> None:
    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform[platform_name])
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )

    mapped = adapter.map_action(_spawn_action(tmp_path), profile=profile).payload
    assert mapped["host_execution"]["worker_observation"] == {
        "schema_version": "1.0",
        "mode": mode,
        "wait_timeout_ms": wait_timeout_ms,
        "max_waits": max_waits,
        "heartbeat_intervals_ms": heartbeat,
        "after_waits": (
            "probe_owner_then_interrupt" if mode == "native_wait"
            else "native_return"
        ),
        "unknown_owner_disposition": (
            "WAIT_RESOURCE/WORKER_OWNERSHIP_UNCERTAIN"
        ),
        "terminal_statuses": ["completed", "failed", "cancelled", "timed_out"],
    }


def test_observation_policy_rejects_changed_wait_budget() -> None:
    from auto_engineering.host.worker_observation import (
        WorkerObservationContract,
        WorkerObservationContractError,
    )

    with pytest.raises(
        WorkerObservationContractError,
        match="WORKER_OBSERVATION_CONTRACT_INVALID",
    ):
        WorkerObservationContract.from_dict({
            "schema_version": "1.0",
            "mode": "native_wait",
            "wait_timeout_ms": 30_000,
            "max_waits": 3,
            "heartbeat_intervals_ms": [30_000, 60_000, 90_000],
            "after_waits": "probe_owner_then_interrupt",
            "unknown_owner_disposition": (
                "WAIT_RESOURCE/WORKER_OWNERSHIP_UNCERTAIN"
            ),
            "terminal_statuses": [
                "completed", "failed", "cancelled", "timed_out"
            ],
        })


def test_compact_action_keeps_observation_policy(tmp_path: Path) -> None:
    from auto_engineering.cli.dev_loop import _compact_host_action
    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CODEX)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(_spawn_action(tmp_path), profile=profile).payload

    compact = _compact_host_action(mapped, tmp_path)
    assert compact["host_execution"]["worker_observation"] == (
        mapped["host_execution"]["worker_observation"]
    )


def test_observation_record_is_bound_to_worker_generation_and_fence(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.worker_observation import (
        WorkerObservationRecord,
        observation_path_for,
    )
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    record = WorkerObservationRecord(
        schema_version="1.0",
        action_message_id="observation-action",
        worker_id="critic-0",
        execution_generation=2,
        fencing_token="b" * 64,
        observed_at="2026-09-02T09:00:00+00:00",
        native_status="unknown",
        wait_attempt=3,
        owner_known=False,
        native_worker_handle="native-critic-0",
    )
    path = observation_path_for(tmp_path, record)
    WorkerObservationStore(tmp_path).save(record)

    assert path == (
        tmp_path / ".ae-state/host-runtime/worker-observations"
        / "observation-action-critic-0-g2.json"
    )
    assert WorkerObservationStore(tmp_path).load(record) == record


def test_observation_store_returns_missing_and_rejects_corrupt_or_mismatched_records(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    record = WorkerObservationRecord(
        schema_version="1.0",
        action_message_id="store-action",
        worker_id="critic-0",
        execution_generation=1,
        fencing_token="d" * 64,
        observed_at="2026-09-02T09:00:00+00:00",
        native_status="running",
        wait_attempt=1,
        owner_known=True,
        native_worker_handle="native-store",
    )
    store = WorkerObservationStore(tmp_path)
    assert store.load(record) is None
    path = store.save(record)
    path.write_text("not-json", encoding="utf-8")
    with pytest.raises(ValueError, match="WORKER_OBSERVATION_RECORD_CORRUPT"):
        store.load(record)
    store.save(record)
    observation_bytes = path.read_bytes()
    ambiguous_observation = observation_bytes.replace(
        b'"native_status":"running"',
        b'"native_status":"failed","native_status":"running"',
    )
    assert ambiguous_observation != observation_bytes
    path.write_bytes(ambiguous_observation)
    with pytest.raises(ValueError, match="WORKER_OBSERVATION_RECORD_CORRUPT"):
        store.load(record)
    store.save(record)
    mismatched = WorkerObservationRecord(
        **{**record.to_dict(), "observed_at": "2026-09-02T09:01:00+00:00"}
    )
    with pytest.raises(ValueError, match="WORKER_OBSERVATION_RECORD_IDENTITY_MISMATCH"):
        store.load(mismatched)


def test_observation_record_rejects_unknown_owner_with_completed_status() -> None:
    from auto_engineering.host.worker_observation import (
        WorkerObservationContractError,
        WorkerObservationRecord,
    )

    record = WorkerObservationRecord(
        schema_version="1.0",
        action_message_id="observation-action",
        worker_id="critic-0",
        execution_generation=1,
        fencing_token="c" * 64,
        observed_at="2026-09-02T09:00:00+00:00",
        native_status="completed",
        wait_attempt=0,
        owner_known=False,
        native_worker_handle=None,
    )
    with pytest.raises(
        WorkerObservationContractError,
        match="WORKER_OBSERVATION_RECORD_INVALID",
    ):
        record.validate()
