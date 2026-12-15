"""从项目原始文件独立复核一次受控中断和一次接续完成。"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from auto_engineering.host.stop_report import HostStopReportStore
from auto_engineering.loop.event_store import SQLiteEventStore


def _source(root: Path, relative: str) -> tuple[bytes, dict[str, Any]]:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not relative:
        raise ValueError("多运行证据路径无效")
    target = root / path
    if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(root):
        raise ValueError("多运行证据文件缺失或不安全")
    raw = target.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("多运行证据不是 JSON 对象")
    return raw, value


def _bytes(root: Path, relative: str, *, error: str) -> bytes:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not relative:
        raise ValueError(error)
    target = root / path
    if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(root):
        raise ValueError(error)
    return target.read_bytes()


def _proof(path: str, raw: bytes) -> dict[str, Any]:
    return {"path": path, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def validate_two_run_chain(root: Path, *, expected_build_id: str) -> dict[str, Any]:
    """两次运行必须有独立且完整的停止、开始、完成与输出证明。"""

    root = root.resolve()
    evidence = root / ".ae-state" / "product-evidence"
    run_dir = evidence / "resume-runs"
    if evidence.is_symlink() or run_dir.is_symlink() or (
        evidence / "adapter-run.json"
    ).exists():
        raise ValueError("多运行证据与单运行回执冲突")
    identity_rel = ".ae-state/product-evidence/build-identity.json"
    initial_rel = ".ae-state/product-evidence/project-start.json"
    interrupt_rel = ".ae-state/product-evidence/adapter-interrupt.json"
    identity_raw, identity = _source(root, identity_rel)
    initial_raw, initial = _source(root, initial_rel)
    interrupt_raw, interrupt = _source(root, interrupt_rel)
    initial_nonce = initial.get("run_nonce")
    initial_started = initial.get("captured_at_epoch")
    interrupted_at = interrupt.get("finished_at_epoch")
    stop_sequence = interrupt.get("event_sequence_at_stop")
    if (
        identity.get("build_id") != expected_build_id
        or initial.get("schema_version") != "2.0"
        or initial.get("state_root_preexisting") is not False
        or not isinstance(initial_nonce, str)
        or re.fullmatch(r"[0-9a-f]{32}", initial_nonce) is None
        or not isinstance(initial_started, int)
        or isinstance(initial_started, bool)
        or initial_started <= 0
        or interrupt.get("schema_version") != "1.0"
        or interrupt.get("run_nonce") != initial_nonce
        or interrupt.get("started_at_epoch") != initial_started
        or not isinstance(interrupted_at, int)
        or isinstance(interrupted_at, bool)
        or interrupted_at < initial_started
        or interrupt.get("exit_code") != 130
        or interrupt.get("build_id") != expected_build_id
        or not isinstance(stop_sequence, int)
        or isinstance(stop_sequence, bool)
        or stop_sequence < 0
    ):
        raise ValueError("首次中断回执身份无效")
    first_output = interrupt.get("output_path")
    bridge_path = interrupt.get("bridge_path")
    report_path = interrupt.get("stop_report_path")
    if not all(isinstance(value, str) for value in (first_output, bridge_path, report_path)):
        raise ValueError("首次中断引用缺失")
    assert isinstance(first_output, str)
    assert isinstance(bridge_path, str)
    assert isinstance(report_path, str)
    output_raw = _bytes(root, first_output, error="首次输出缺失")
    bridge_raw, bridge = _source(root, bridge_path)
    report_raw, report = _source(root, report_path)
    if (
        hashlib.sha256(output_raw).hexdigest() != interrupt.get("output_sha256")
        or hashlib.sha256(bridge_raw).hexdigest() != interrupt.get("bridge_sha256")
        or hashlib.sha256(report_raw).hexdigest() != interrupt.get("stop_report_sha256")
        or bridge_path != f"{first_output}.stop-report.json"
        or bridge.get("stop_report_path") != report_path
        or bridge.get("reason_code") != "HOST_PROCESS_INTERRUPTED"
        or report.get("reason_code") != "HOST_PROCESS_INTERRUPTED"
        or report.get("thread_id") != interrupt.get("thread_id")
        or report.get("action_message_id") != interrupt.get("action_message_id")
        or report.get("host_session_id") != interrupt.get("host_session_id")
        or report.get("build_id") != expected_build_id
    ):
        raise ValueError("首次中断证明已变化或错绑")
    thread_id = interrupt.get("thread_id")
    action_id = interrupt.get("action_message_id")
    session_id = interrupt.get("host_session_id")
    platform = interrupt.get("platform")
    generation = interrupt.get("execution_generation")
    if (
        not isinstance(thread_id, str)
        or not isinstance(action_id, str)
        or not isinstance(session_id, str)
        or not isinstance(platform, str)
        or not isinstance(generation, int)
        or isinstance(generation, bool)
        or not HostStopReportStore(root).owner_termination_proven_for_action(
            thread_id=thread_id, action_message_id=action_id,
            execution_generation=generation, current_session_id=None,
            expected_build_id=expected_build_id,
            expected_owner_session_id=session_id, expected_platform=platform,
        )
    ):
        raise ValueError("首次 owner 退出证明无效")
    starts = list(run_dir.glob("*.start.json")) if run_dir.is_dir() else []
    finishes = list(run_dir.glob("*.finish.json")) if run_dir.is_dir() else []
    if len(starts) != 1 or len(finishes) != 1:
        raise ValueError("接续运行数量或完成回执无效")
    start_path = starts[0].relative_to(root).as_posix()
    finish_path = finishes[0].relative_to(root).as_posix()
    start_raw, start = _source(root, start_path)
    finish_raw, finish = _source(root, finish_path)
    nonce = start.get("run_nonce")
    second_started = start.get("started_at_epoch")
    second_output = start.get("output_path")
    if (
        start.get("schema_version") != "1.0"
        or not isinstance(nonce, str)
        or re.fullmatch(r"[0-9a-f]{32}", nonce) is None
        or nonce == initial_nonce
        or starts[0].name != f"{nonce}.start.json"
        or finishes[0].name != f"{nonce}.finish.json"
        or not isinstance(second_started, int)
        or isinstance(second_started, bool)
        or second_started < interrupted_at
        or start.get("build_id") != expected_build_id
        or start.get("build_identity_sha256") != hashlib.sha256(identity_raw).hexdigest()
        or start.get("project_start_sha256") != hashlib.sha256(initial_raw).hexdigest()
        or start.get("previous_receipt_path") != "adapter-interrupt.json"
        or start.get("previous_receipt_sha256") != hashlib.sha256(interrupt_raw).hexdigest()
        or not isinstance(second_output, str)
        or second_output == first_output
        or finish.get("schema_version") != "1.0"
        or finish.get("run_nonce") != nonce
        or finish.get("start_sha256") != hashlib.sha256(start_raw).hexdigest()
        or finish.get("output_path") != second_output
        or finish.get("exit_code") != 0
    ):
        raise ValueError("接续回执身份无效")
    second_output_raw = _bytes(root, second_output, error="接续输出缺失")
    if hashlib.sha256(second_output_raw).hexdigest() != finish.get("output_sha256"):
        raise ValueError("接续输出已变化")
    return {
        "mode": "two_run_recovery",
        "build_identity": _proof(identity_rel, identity_raw),
        "project_start": _proof(initial_rel, initial_raw),
        "first_interrupt": _proof(interrupt_rel, interrupt_raw),
        "resume_start": _proof(start_path, start_raw),
        "resume_finish": _proof(finish_path, finish_raw),
        "first_stop_report": _proof(report_path, report_raw),
        "host_outputs": [first_output, second_output],
        "thread_id": thread_id,
        "action_message_id": action_id,
        "event_sequence_at_stop": stop_sequence,
    }


def validate_two_run_event_binding(root: Path, chain: dict[str, Any]) -> None:
    """原中断 Action 只能签发一次、接受一次，并先于 Loop 终态。"""

    thread_id = chain.get("thread_id")
    action_id = chain.get("action_message_id")
    stop_sequence = chain.get("event_sequence_at_stop")
    if (
        not isinstance(thread_id, str) or not isinstance(action_id, str)
        or not isinstance(stop_sequence, int) or isinstance(stop_sequence, bool)
    ):
        raise ValueError("多运行事件身份缺失")
    with SQLiteEventStore(root / ".ae-state" / "events.db", read_only=True) as store:
        if store.thread_ids() != [thread_id]:
            raise ValueError("多运行事件 thread 不匹配")
        stream = store.load_stream(thread_id)
    issued = []
    accepted = []
    completed = []
    for event in stream:
        kind = event.event_type.value
        if kind == "ActionIssued":
            action = (
                event.payload.get("action")
                if isinstance(event.payload, Mapping) else None
            )
            if isinstance(action, Mapping) and action.get("message_id") == action_id:
                issued.append(event.sequence)
        elif kind == "ResultAccepted" and event.causation_id == action_id:
            accepted.append(event.sequence)
        elif kind == "LoopCompleted":
            completed.append(event.sequence)
    if (
        len(issued) != 1 or len(accepted) != 1 or len(completed) != 1
        or not issued[0] <= stop_sequence < accepted[0] < completed[0]
    ):
        raise ValueError("中断 Action 的接受事件不唯一或未到终态")
