"""发布候选在同一项目多次适配器调用时的不可覆盖运行回执。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path

from auto_engineering.host.resume_preflight import validate_resume_evidence
from auto_engineering.host.stop_report import HostStopReportStore
from auto_engineering.loop.event_store import SQLiteEventStore


def _read(path: Path) -> tuple[bytes, dict[str, object]]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("运行证据文件不安全")
    raw = path.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("运行证据不是 JSON 对象")
    return raw, value


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _relative_file(root: Path, path: Path) -> tuple[str, bytes]:
    resolved = path.resolve()
    if path.is_symlink() or not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError("运行输出不在项目根内")
    return resolved.relative_to(root).as_posix(), resolved.read_bytes()


def _save_new(path: Path, payload: dict[str, object]) -> None:
    if path.parent.is_symlink():
        raise ValueError("运行回执目录不安全")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        raise ValueError("运行回执已存在")
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode()
    descriptor, temporary_name = tempfile.mkstemp(prefix=".run-chain-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary_name, path)
    finally:
        Path(temporary_name).unlink(missing_ok=True)


def record_first_interrupt(
    root: Path, output: Path, *, build_id: str, nonce: str, started_at: int
) -> Path:
    """仅在正式 HostProcessExit 已确认时记录首次受控停止。"""

    root = root.resolve()
    validate_resume_evidence(root)
    evidence = root / ".ae-state" / "product-evidence"
    _, identity = _read(evidence / "build-identity.json")
    _, start = _read(evidence / "project-start.json")
    if (
        identity.get("build_id") != build_id
        or start.get("run_nonce") != nonce
        or start.get("captured_at_epoch") != started_at
    ):
        raise ValueError("首次运行身份不匹配")
    output_path, output_raw = _relative_file(root, output)
    bridge_path = Path(str(output) + ".stop-report.json")
    bridge_relative, bridge_raw = _relative_file(root, bridge_path)
    bridge = json.loads(bridge_raw)
    if not isinstance(bridge, dict):
        raise ValueError("宿主停止桥接证据无效")
    report_value = bridge.get("stop_report_path")
    if (
        bridge.get("reason_code") != "HOST_PROCESS_INTERRUPTED"
        or bridge.get("lease_cleared") is not True
        or not isinstance(report_value, str)
        or Path(report_value).is_absolute()
        or ".." in Path(report_value).parts
    ):
        raise ValueError("缺少受控停止证明")
    report_path, report_raw = _relative_file(root, root / report_value)
    report = json.loads(report_raw)
    if not isinstance(report, dict):
        raise ValueError("停止报告无效")
    thread_id = report.get("thread_id")
    action_id = report.get("action_message_id")
    session_id = report.get("host_session_id")
    platform = report.get("platform")
    continuation = report.get("continuation")
    action_identity = (
        continuation.get("action_identity") if isinstance(continuation, dict) else None
    )
    generation = (
        action_identity.get("execution_generation")
        if isinstance(action_identity, dict) else None
    )
    if (
        report.get("build_id") != build_id
        or report.get("disposition") != "CONTINUE"
        or report.get("reason_code") != "HOST_PROCESS_INTERRUPTED"
        or report.get("lease_cleared") is not True
        or not isinstance(thread_id, str)
        or not isinstance(action_id, str)
        or not isinstance(session_id, str)
        or not isinstance(platform, str)
        or not isinstance(generation, int)
        or isinstance(generation, bool)
        or not HostStopReportStore(root).owner_termination_proven_for_action(
            thread_id=thread_id, action_message_id=action_id,
            execution_generation=generation, current_session_id=None,
            expected_build_id=build_id, expected_owner_session_id=session_id,
            expected_platform=platform,
        )
    ):
        raise ValueError("停止报告与原运行不匹配")
    with SQLiteEventStore(root / ".ae-state" / "events.db", read_only=True) as store:
        if store.thread_ids() != [thread_id]:
            raise ValueError("停止时的 Loop thread 不匹配")
        events = store.load_stream(thread_id)
    issued = [
        event for event in events
        if event.event_type.value == "ActionIssued"
        and isinstance(event.payload.get("action"), Mapping)
        and event.payload["action"].get("message_id") == action_id
    ]
    if len(issued) != 1 or any(
        event.event_type.value == "ResultAccepted"
        and event.causation_id == action_id
        for event in events
    ):
        raise ValueError("停止时原 Action 不在待接续状态")
    stop_sequence = max(event.sequence for event in events)
    path = evidence / "adapter-interrupt.json"
    _save_new(path, {
        "schema_version": "1.0",
        "run_nonce": nonce,
        "started_at_epoch": started_at,
        "finished_at_epoch": int(time.time()),
        "exit_code": 130,
        "build_id": build_id,
        "output_path": output_path,
        "output_sha256": _digest(output_raw),
        "bridge_path": bridge_relative,
        "bridge_sha256": _digest(bridge_raw),
        "stop_report_path": report_path,
        "stop_report_sha256": _digest(report_raw),
        "thread_id": thread_id,
        "action_message_id": action_id,
        "host_session_id": session_id,
        "platform": platform,
        "execution_generation": generation,
        "event_sequence_at_stop": stop_sequence,
    })
    return path


def start_resume(
    root: Path, output: Path, *, build_id: str, nonce: str, started_at: int
) -> Path:
    root = root.resolve()
    if re.fullmatch(r"[0-9a-f]{32}", nonce) is None or started_at <= 0:
        raise ValueError("接续运行身份无效")
    validate_resume_evidence(root)
    evidence = root / ".ae-state" / "product-evidence"
    identity_raw, identity = _read(evidence / "build-identity.json")
    if identity.get("build_id") != build_id:
        raise ValueError("接续 Build 不匹配")
    start_raw, start = _read(evidence / "project-start.json")
    original_started_at = start.get("captured_at_epoch")
    if not isinstance(original_started_at, int) or started_at < original_started_at:
        raise ValueError("接续开始时间早于首次启动")
    receipt_path = evidence / "adapter-run.json"
    interrupted_path = evidence / "adapter-interrupt.json"
    if interrupted_path.is_file() and not interrupted_path.is_symlink():
        receipt_raw, interrupted = _read(interrupted_path)
        previous_receipt = "adapter-interrupt.json"
        if interrupted.get("run_nonce") != start.get("run_nonce") or (
            interrupted.get("build_id") != build_id
        ):
            raise ValueError("接续停止回执身份不匹配")
        bridge_value = interrupted.get("bridge_path")
        report_value = interrupted.get("stop_report_path")
        if not isinstance(bridge_value, str) or not isinstance(report_value, str):
            raise ValueError("接续停止引用无效")
        _, bridge_raw = _relative_file(root, root / bridge_value)
        _, report_raw = _relative_file(root, root / report_value)
        if (
            _digest(bridge_raw) != interrupted.get("bridge_sha256")
            or _digest(report_raw) != interrupted.get("stop_report_sha256")
        ):
            raise ValueError("接续停止引用已变化")
        report = json.loads(report_raw)
        thread_id = interrupted.get("thread_id")
        action_id = interrupted.get("action_message_id")
        session_id = interrupted.get("host_session_id")
        platform = interrupted.get("platform")
        generation = interrupted.get("execution_generation")
        if not isinstance(report, dict) or (
            report.get("thread_id") != thread_id
            or report.get("action_message_id") != action_id
            or report.get("host_session_id") != session_id
            or report.get("build_id") != build_id
            or not isinstance(thread_id, str)
            or not isinstance(action_id, str)
            or not isinstance(session_id, str)
            or not isinstance(platform, str)
            or not isinstance(generation, int)
            or not HostStopReportStore(root).owner_termination_proven_for_action(
                thread_id=thread_id,
                action_message_id=action_id,
                execution_generation=generation,
                current_session_id=None, expected_build_id=build_id,
                expected_owner_session_id=session_id,
                expected_platform=platform,
            )
        ):
            raise ValueError("接续时原 owner 退出证明无效")
    elif interrupted_path.exists() or interrupted_path.is_symlink():
        raise ValueError("接续停止回执路径不安全")
    elif receipt_path.is_file() and not receipt_path.is_symlink():
        receipt_raw, _ = _read(receipt_path)
        previous_receipt = "adapter-run.json"
    else:
        raise ValueError("接续缺少前次运行证明")
    output_path = output.resolve()
    if not output_path.is_relative_to(root):
        raise ValueError("接续输出路径不在项目根内")
    path = evidence / "resume-runs" / f"{nonce}.start.json"
    _save_new(path, {
        "schema_version": "1.0",
        "run_nonce": nonce,
        "started_at_epoch": started_at,
        "build_id": build_id,
        "build_identity_sha256": _digest(identity_raw),
        "project_start_sha256": _digest(start_raw),
        "previous_receipt_path": previous_receipt,
        "previous_receipt_sha256": _digest(receipt_raw),
        "output_path": output_path.relative_to(root).as_posix(),
    })
    return path


def finish_resume(root: Path, *, nonce: str, exit_code: int) -> Path:
    root = root.resolve()
    evidence = root / ".ae-state" / "product-evidence" / "resume-runs"
    if re.fullmatch(r"[0-9a-f]{32}", nonce) is None or not 0 <= exit_code <= 255:
        raise ValueError("接续完成身份无效")
    start_path = evidence / f"{nonce}.start.json"
    start_raw, start = _read(start_path)
    if start.get("run_nonce") != nonce:
        raise ValueError("接续开始身份不匹配")
    output_value = start.get("output_path")
    if not isinstance(output_value, str) or Path(output_value).is_absolute():
        raise ValueError("接续输出路径无效")
    output_path, output_raw = _relative_file(root, root / output_value)
    path = evidence / f"{nonce}.finish.json"
    _save_new(path, {
        "schema_version": "1.0",
        "run_nonce": nonce,
        "start_sha256": _digest(start_raw),
        "output_path": output_path,
        "output_sha256": _digest(output_raw),
        "exit_code": exit_code,
    })
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="不可覆盖的接续运行回执")
    commands = parser.add_subparsers(dest="command", required=True)
    begin = commands.add_parser("start")
    begin.add_argument("--project-root", type=Path, required=True)
    begin.add_argument("--output", type=Path, required=True)
    begin.add_argument("--build-id", required=True)
    begin.add_argument("--nonce", required=True)
    begin.add_argument("--started-at", type=int, required=True)
    interrupt = commands.add_parser("interrupt")
    interrupt.add_argument("--project-root", type=Path, required=True)
    interrupt.add_argument("--output", type=Path, required=True)
    interrupt.add_argument("--build-id", required=True)
    interrupt.add_argument("--nonce", required=True)
    interrupt.add_argument("--started-at", type=int, required=True)
    end = commands.add_parser("finish")
    end.add_argument("--project-root", type=Path, required=True)
    end.add_argument("--nonce", required=True)
    end.add_argument("--exit-code", type=int, required=True)
    args = parser.parse_args()
    try:
        if args.command == "start":
            start_resume(
                args.project_root, args.output, build_id=args.build_id,
                nonce=args.nonce, started_at=args.started_at,
            )
        elif args.command == "interrupt":
            record_first_interrupt(
                args.project_root, args.output, build_id=args.build_id,
                nonce=args.nonce, started_at=args.started_at,
            )
        else:
            finish_resume(args.project_root, nonce=args.nonce, exit_code=args.exit_code)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        parser.exit(75, f"RUN_CHAIN_INVALID: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
