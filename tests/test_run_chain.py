"""多次适配器运行的首次受控中断证明。"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from auto_engineering.host.host_run_lease import (
    HostRunLease,
    HostRunLeaseStore,
    fencing_token_for,
)
from auto_engineering.host.run_chain import (
    finish_resume,
    record_first_interrupt,
    start_resume,
)
from auto_engineering.host.run_chain_validation import (
    validate_two_run_chain,
    validate_two_run_event_binding,
)
from auto_engineering.host.stop_report import HostStopReport, HostStopReportStore
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType


def _first_run(tmp_path: Path) -> tuple[Path, HostRunLease, Path]:
    evidence = tmp_path / ".ae-state/product-evidence"
    evidence.mkdir(parents=True)
    (evidence / "build-identity.json").write_text(
        json.dumps({"build_id": "build-1"}), encoding="utf-8"
    )
    started = int(time.time()) - 5
    (evidence / "project-start.json").write_text(json.dumps({
        "schema_version": "2.0", "state_root_preexisting": False,
        "captured_at_epoch": started,
        "run_nonce": "a" * 32,
    }), encoding="utf-8")
    lease = HostRunLease(
        schema_version="1.0", thread_id="thread-1",
        action_message_id="action-1", platform="claude-code",
        host_session_id="session-1", build_id="build-1",
        disposition="CONTINUE", continuation_required=True,
        yield_allowed=False,
        fencing_token=fencing_token_for("action-1", "session-1", 1),
    )
    report = HostStopReport.from_lease(
        lease, event_name="HostProcessExit",
        termination_category="host_process_exited_with_continue",
        reason="controlled stop", lease_cleared=True,
        reason_code="HOST_PROCESS_INTERRUPTED",
    )
    report_path = HostStopReportStore(tmp_path).save(report)
    with SQLiteEventStore(tmp_path / ".ae-state/events.db") as store:
        store.append([LoopEvent.create(
            thread_id="thread-1", sequence=0,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": {"message_id": "action-1", "action": "architect"}},
            correlation_id="thread-1",
        )])
    output = tmp_path / "host-output.jsonl"
    output.write_text("first native output\n", encoding="utf-8")
    Path(str(output) + ".stop-report.json").write_text(json.dumps({
        "reason_code": "HOST_PROCESS_INTERRUPTED",
        "lease_cleared": True,
        "stop_report_path": report_path.relative_to(tmp_path).as_posix(),
    }), encoding="utf-8")
    return output, lease, report_path


def test_controlled_interrupt_receipt_allows_distinct_resume_run(tmp_path: Path) -> None:
    output, _, _ = _first_run(tmp_path)
    first_start = json.loads(
        (tmp_path / ".ae-state/product-evidence/project-start.json").read_text()
    )

    proof = record_first_interrupt(
        tmp_path, output, build_id="build-1", nonce="a" * 32,
        started_at=first_start["captured_at_epoch"],
    )
    assert json.loads(proof.read_text())["exit_code"] == 130
    with pytest.raises(ValueError, match="运行回执已存在"):
        record_first_interrupt(
            tmp_path, output, build_id="build-1", nonce="a" * 32,
            started_at=first_start["captured_at_epoch"],
        )
    second_start = start_resume(
        tmp_path, tmp_path / "second.jsonl", build_id="build-1",
        nonce="b" * 32, started_at=int(time.time()),
    )
    assert json.loads(second_start.read_text())["run_nonce"] == "b" * 32


def test_interrupt_receipt_rejects_active_old_owner(tmp_path: Path) -> None:
    output, lease, _ = _first_run(tmp_path)
    HostRunLeaseStore(tmp_path).save(lease)
    started = json.loads(
        (tmp_path / ".ae-state/product-evidence/project-start.json").read_text()
    )["captured_at_epoch"]

    with pytest.raises(ValueError, match="停止报告与原运行不匹配"):
        record_first_interrupt(
            tmp_path, output, build_id="build-1", nonce="a" * 32,
            started_at=started,
        )
    assert not (tmp_path / ".ae-state/product-evidence/adapter-interrupt.json").exists()


def test_interrupt_receipt_rejects_tampered_bridge(tmp_path: Path) -> None:
    output, _, _ = _first_run(tmp_path)
    bridge = Path(str(output) + ".stop-report.json")
    bridge.write_text(json.dumps({"reason_code": "HOST_PROCESS_INTERRUPTED"}))
    started = json.loads(
        (tmp_path / ".ae-state/product-evidence/project-start.json").read_text()
    )["captured_at_epoch"]

    with pytest.raises(ValueError, match="缺少受控停止证明"):
        record_first_interrupt(
            tmp_path, output, build_id="build-1", nonce="a" * 32,
            started_at=started,
        )


def test_resume_rechecks_old_owner_and_stop_report_bytes(tmp_path: Path) -> None:
    output, lease, report_path = _first_run(tmp_path)
    started = json.loads(
        (tmp_path / ".ae-state/product-evidence/project-start.json").read_text()
    )["captured_at_epoch"]
    record_first_interrupt(
        tmp_path, output, build_id="build-1", nonce="a" * 32,
        started_at=started,
    )
    HostRunLeaseStore(tmp_path).save(lease)
    with pytest.raises(ValueError, match="原 owner 退出证明无效"):
        start_resume(
            tmp_path, tmp_path / "second.jsonl", build_id="build-1",
            nonce="b" * 32, started_at=int(time.time()),
        )
    HostRunLeaseStore(tmp_path).clear()
    report_path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="接续停止引用已变化"):
        start_resume(
            tmp_path, tmp_path / "second.jsonl", build_id="build-1",
            nonce="b" * 32, started_at=int(time.time()),
        )


def test_two_run_chain_reloads_original_outputs_and_receipts(tmp_path: Path) -> None:
    output, _, _ = _first_run(tmp_path)
    started = json.loads(
        (tmp_path / ".ae-state/product-evidence/project-start.json").read_text()
    )["captured_at_epoch"]
    record_first_interrupt(
        tmp_path, output, build_id="build-1", nonce="a" * 32,
        started_at=started,
    )
    second_output = tmp_path / "second.jsonl"
    start_resume(
        tmp_path, second_output, build_id="build-1",
        nonce="b" * 32, started_at=int(time.time()),
    )
    second_output.write_text("second native output\n", encoding="utf-8")
    finish_resume(tmp_path, nonce="b" * 32, exit_code=0)

    proof = validate_two_run_chain(tmp_path, expected_build_id="build-1")
    assert proof["mode"] == "two_run_recovery"
    assert proof["host_outputs"] == ["host-output.jsonl", "second.jsonl"]
    second_output.write_text("altered native output\n", encoding="utf-8")
    with pytest.raises(ValueError, match="接续输出已变化"):
        validate_two_run_chain(tmp_path, expected_build_id="build-1")


def test_event_binding_rejects_result_accepted_before_recorded_stop(tmp_path: Path) -> None:
    _first_run(tmp_path)
    with SQLiteEventStore(tmp_path / ".ae-state/events.db") as store:
        store.append([
            LoopEvent.create(
                thread_id="thread-1", sequence=1,
                event_type=LoopEventType.RESULT_ACCEPTED,
                payload={}, correlation_id="thread-1", causation_id="action-1",
            ),
            LoopEvent.create(
                thread_id="thread-1", sequence=2,
                event_type=LoopEventType.LOOP_COMPLETED,
                payload={}, correlation_id="thread-1",
            ),
        ])
    chain = {
        "thread_id": "thread-1", "action_message_id": "action-1",
        "event_sequence_at_stop": 0,
    }
    validate_two_run_event_binding(tmp_path, chain)
    chain["event_sequence_at_stop"] = 1
    with pytest.raises(ValueError, match="中断 Action 的接受事件不唯一或未到终态"):
        validate_two_run_event_binding(tmp_path, chain)
