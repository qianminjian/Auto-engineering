"""Stop Report 按 Action 隔离索引的安全回归。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from auto_engineering.cli.host_resume_platform import resume_host_platform
from auto_engineering.host.runtime_driver import (
    HostRunLease,
    fencing_token_for,
)
from auto_engineering.host.stop_report import (
    HostStopReport,
    HostStopReportError,
    HostStopReportStore,
)


def _report(
    *,
    thread_id: str,
    action_id: str,
    session_id: str,
    platform: str = "codex",
    generation: int = 1,
) -> HostStopReport:
    lease = HostRunLease(
        schema_version="1.0",
        thread_id=thread_id,
        action_message_id=action_id,
        platform=platform,
        host_session_id=session_id,
        build_id="build-test",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
        execution_generation=generation,
        fencing_token=fencing_token_for(action_id, session_id, generation),
    )
    return HostStopReport.from_lease(
        lease,
        event_name="HostProcessExit",
        termination_category="host_process_exited_with_continue",
        reason="HOST_PROCESS_INTERRUPTED",
        lease_cleared=True,
    )


def _write_legacy_report(store: HostStopReportStore, report: HostStopReport) -> Path:
    store.root.mkdir(parents=True, exist_ok=True)
    path = store.path_for(report)
    path.write_text(json.dumps(report.to_dict()), encoding="utf-8")
    return path


def test_indexed_recovery_ignores_damage_to_another_action_but_rejects_it_for_owner(
    tmp_path: Path,
) -> None:
    store = HostStopReportStore(tmp_path)
    owner = _report(
        thread_id="thread-owner",
        action_id="action-owner",
        session_id="session-owner",
    )
    unrelated = _report(
        thread_id="thread-other",
        action_id="action-other",
        session_id="session-other",
    )
    _write_legacy_report(store, owner)
    unrelated_path = _write_legacy_report(store, unrelated)

    assert store.latest_generation_for_action(
        thread_id="thread-owner",
        action_message_id="action-owner",
    ) == 1
    assert store.index_path.is_file()

    damaged_bytes = b"{damaged unrelated report"
    unrelated_path.write_bytes(damaged_bytes)

    assert store.latest_generation_for_action(
        thread_id="thread-owner",
        action_message_id="action-owner",
    ) == 1
    assert store.owner_termination_proven_for_action(
        thread_id="thread-owner",
        action_message_id="action-owner",
        execution_generation=1,
        current_session_id="session-new",
        expected_build_id="build-test",
    )
    assert resume_host_platform(
        tmp_path,
        {"thread_id": "thread-owner", "message_id": "action-owner"},
    ) == "codex"
    assert unrelated_path.read_bytes() == damaged_bytes

    with pytest.raises(
        HostStopReportError,
        match="HOST_STOP_REPORT_INDEXED_REPORT_INVALID",
    ):
        store.latest_generation_for_action(
            thread_id="thread-other",
            action_message_id="action-other",
        )


def test_unindexed_post_migration_report_fails_closed_without_deleting_evidence(
    tmp_path: Path,
) -> None:
    store = HostStopReportStore(tmp_path)
    report = _report(
        thread_id="thread-known",
        action_id="action-known",
        session_id="session-known",
    )
    _write_legacy_report(store, report)
    assert store.latest_generation_for_action(
        thread_id="thread-known",
        action_message_id="action-known",
    ) == 1

    unknown_path = store.root / "unindexed-report.json"
    unknown_bytes = b"not-json"
    unknown_path.write_bytes(unknown_bytes)

    with pytest.raises(
        HostStopReportError,
        match="HOST_STOP_REPORT_INDEX_UNTRACKED_REPORT",
    ):
        store.latest_generation_for_action(
            thread_id="thread-known",
            action_message_id="action-known",
        )
    assert unknown_path.read_bytes() == unknown_bytes


def test_unclassifiable_legacy_report_blocks_migration_and_is_preserved(
    tmp_path: Path,
) -> None:
    store = HostStopReportStore(tmp_path)
    report = _report(
        thread_id="thread-valid",
        action_id="action-valid",
        session_id="session-valid",
    )
    valid_path = _write_legacy_report(store, report)
    corrupt_path = store.root / "legacy-corrupt.json"
    corrupt_bytes = b"{cannot identify owner"
    corrupt_path.write_bytes(corrupt_bytes)

    with pytest.raises(
        HostStopReportError,
        match="HOST_STOP_REPORT_INDEX_MIGRATION_REQUIRED",
    ):
        store.latest_generation_for_action(
            thread_id="thread-valid",
            action_message_id="action-valid",
        )

    assert not store.index_path.exists()
    assert valid_path.is_file()
    assert corrupt_path.read_bytes() == corrupt_bytes


def test_legacy_migration_rejects_mismatched_nested_action_identity(
    tmp_path: Path,
) -> None:
    store = HostStopReportStore(tmp_path)
    report = _report(
        thread_id="thread-outer",
        action_id="action-outer",
        session_id="session-outer",
    )
    path = _write_legacy_report(store, report)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["continuation"]["action_identity"]["message_id"] = "action-forged"
    raw = json.dumps(payload).encode("utf-8")
    path.write_bytes(raw)

    with pytest.raises(
        HostStopReportError,
        match="HOST_STOP_REPORT_INDEX_MIGRATION_REQUIRED",
    ):
        store.latest_generation_for_action(
            thread_id="thread-outer",
            action_message_id="action-outer",
        )

    assert not store.index_path.exists()
    assert path.read_bytes() == raw


def test_corrupt_index_cannot_supply_a_path_outside_stop_report_directory(
    tmp_path: Path,
) -> None:
    store = HostStopReportStore(tmp_path)
    report = _report(
        thread_id="thread-safe",
        action_id="action-safe",
        session_id="session-safe",
    )
    _write_legacy_report(store, report)
    assert store.latest_generation_for_action(
        thread_id="thread-safe",
        action_message_id="action-safe",
    ) == 1

    index = json.loads(store.index_path.read_text(encoding="utf-8"))
    name, entry = next(iter(index["reports"].items()))
    del index["reports"][name]
    index["reports"]["../outside.json"] = entry
    store.index_path.write_text(json.dumps(index), encoding="utf-8")

    with pytest.raises(HostStopReportError, match="HOST_STOP_REPORT_INDEX_INVALID"):
        store.latest_generation_for_action(
            thread_id="thread-safe",
            action_message_id="action-safe",
        )
