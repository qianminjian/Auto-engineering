"""新版三场景只验证 Core 原始事实，不产生产品 L3 通过声明。"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tarfile
import time
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest

from auto_engineering.engine.state import EngineState
from auto_engineering.host.codex_session_binding import CodexAdapterSessionBindingStore
from auto_engineering.host.host_run_lease import HostRunLease, fencing_token_for
from auto_engineering.host.run_chain import (
    finish_resume,
    record_first_interrupt,
    start_resume,
)
from auto_engineering.host.stop_report import HostStopReport, HostStopReportStore
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType
from scripts.l3_core_scenarios import (
    L3CoreScenarioError,
    read_runtime_evidence,
    validate_l3_core_scenarios,
)
from scripts.l3_host_output import (
    L3HostOutputError,
    _claude_agent_handles,
    _codex_jsonl,
    _codex_spawn_handles,
    validate_l3_host_outputs,
)
from scripts.l3_scenario_binding import event_stream_sha256
from scripts.product_acceptance import _read_candidate_build_info
from tests.test_product_evidence_collector import _create_loop_candidate, _create_project


def _design(archive: Path, name: str) -> str:
    with tarfile.open(archive, "r:gz") as package:
        source = package.extractfile(f"tests/fixtures/golden/{name}")
        assert source is not None
        return source.read().decode("utf-8")


@pytest.mark.parametrize("turns", [
    ["started", "started", "completed"],
    ["started", "completed", "completed"],
    ["completed", "started", "completed"],
    ["started", "failed", "started", "completed"],
    ["started", "failed", "completed"],
])
def test_codex_rejects_broken_turn_sequence_even_with_final_usage(turns: list[str]) -> None:
    events = [{"type": "thread.started", "thread_id": "session"}]
    for name in turns:
        event = {"type": f"turn.{name}"}
        events.append(event)
    raw = b"\n".join(json.dumps({
        **item, "usage": {"input_tokens": 1, "output_tokens": 1},
    }).encode() for item in events)
    with pytest.raises(L3HostOutputError, match="L3_CODEX_"):
        _codex_jsonl(raw, completed=True)


def test_codex_accepts_multiple_turns_and_only_final_recovery_interruption() -> None:
    first = _codex_output(completed=True)
    second = first.split("\n", 1)[1]
    assert _codex_jsonl((first + second).encode(), completed=True) == ("native-thread",)
    interrupted = (first + '{"type":"turn.started"}\n').encode()
    assert _codex_jsonl(interrupted, completed=False) == ("native-thread",)
    with pytest.raises(L3HostOutputError, match="L3_CODEX_OUTPUT_NOT_TERMINAL"):
        _codex_jsonl(interrupted, completed=True)


def _codex_output(
    *, completed: bool, session_id: str = "native-thread",
    spawn_handles: tuple[str, ...] = (),
) -> str:
    events = [
        {"type": "thread.started", "thread_id": session_id},
        {"type": "turn.started"},
    ]
    for index, handle in enumerate(spawn_handles):
        item = {"type": "collab_tool_call", "tool": "spawn_agent",
                "id": f"spawn-{index}", "status": "completed",
                "receiver_thread_ids": [handle]}
        events.extend([
            {"type": "item.started", "item": {**item, "status": "in_progress",
                                                "receiver_thread_ids": []}},
            {"type": "item.completed", "item": item},
        ])
    if completed:
        events.append({"type": "turn.completed", "usage": {
            "input_tokens": 1, "output_tokens": 1,
        }})
    return "".join(json.dumps(event) + "\n" for event in events)


def _recovery_interrupt(
    root: Path, action_id: str, build_id: str, thread_id: str,
) -> None:
    lease = HostRunLease(
        schema_version="1.0", thread_id=thread_id,
        action_message_id=action_id, platform="codex",
        host_session_id="session-initial", build_id=build_id,
        disposition="CONTINUE", continuation_required=True,
        yield_allowed=False,
        fencing_token=fencing_token_for(action_id, "session-initial", 1),
    )
    report = HostStopReport.from_lease(
        lease, event_name="HostProcessExit",
        termination_category="host_process_exited_with_continue",
        reason="controlled stop", lease_cleared=True,
        reason_code="HOST_PROCESS_INTERRUPTED",
    )
    report_path = HostStopReportStore(root).save(report)
    output = root / "first.jsonl"
    output.write_text(_codex_output(
        completed=False, session_id="native-first",
        spawn_handles=("native-architect-action-architect-0",),
    ), encoding="utf-8")
    Path(str(output) + ".stop-report.json").write_text(json.dumps({
        "reason_code": "HOST_PROCESS_INTERRUPTED",
        "lease_cleared": True,
        "stop_report_path": report_path.relative_to(root).as_posix(),
    }), encoding="utf-8")
    start = json.loads(
        (root / ".ae-state/product-evidence/project-start.json").read_text()
    )
    record_first_interrupt(
        root, output, build_id=build_id, nonce=start["run_nonce"],
        started_at=start["captured_at_epoch"],
    )
    second = root / "second.jsonl"
    start_resume(
        root, second, build_id=build_id, nonce="b" * 32,
        started_at=int(time.time()),
    )
    second.write_text(_codex_output(
        completed=True, session_id="native-second",
        spawn_handles=("native-developer-action-developer-0",
                       "native-critic-action-critic-0"),
    ), encoding="utf-8")


def _bundle(
    tmp_path: Path, *, omit_usage: tuple[str, str] | None = None,
    rejection_session: str = "native-rejection",
) -> tuple[dict, Path]:
    archive_name, build_id = _create_loop_candidate(tmp_path)
    archive = Path(archive_name)
    candidate = _read_candidate_build_info(archive)
    normal_design = _design(archive, "l3_canary_design.md")
    negative_design = _design(archive, "l3_structure_rejection_design.md")
    scenarios: dict[str, dict[str, str]] = {}
    for name in ("normal", "structure_rejection", "controlled_recovery"):
        root = tmp_path / name
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        design_text = negative_design if name == "structure_rejection" else normal_design
        if name != "structure_rejection":
            _write_sdist(root)
        design_digest = hashlib.sha256(design_text.encode()).hexdigest()
        if name == "structure_rejection":
            (root / "design.md").write_text(design_text, encoding="utf-8")
            proof_dir = root / ".ae-state/product-evidence"
            proof_dir.mkdir(parents=True)
            (proof_dir / "build-identity.json").write_text(json.dumps({
                "version": candidate["version"], "build_id": build_id,
                "source_kind": "packaged",
                "content_sha256": candidate["content_sha256"],
            }), encoding="utf-8")
            started_at = int(time.time())
            nonce = "a" * 32
            (proof_dir / "project-start.json").write_text(json.dumps({
                "schema_version": "2.0", "state_root_preexisting": False,
                "captured_at_epoch": started_at, "run_nonce": nonce,
            }), encoding="utf-8")
            (proof_dir / "adapter-run.json").write_text(json.dumps({
                "schema_version": "1.0", "run_nonce": nonce,
                "started_at_epoch": started_at,
                "finished_at_epoch": started_at + 1, "exit_code": 0,
            }), encoding="utf-8")
            thread_id = "negative-thread"
            gate = {
                "action": "gate", "message_id": "negative-gate",
                "stage": "gap_scan", "thread_id": thread_id,
                "gate": {
                    "id": "design_structure_preflight",
                    "reason_code": "DESIGN_STRUCTURE_PREFLIGHT_REQUIRED",
                },
                "extensions": {"ae": {
                    "runtime_revision": {"engine_build_id": build_id},
                }},
            }
            with SQLiteEventStore(root / ".ae-state/events.db") as store:
                store.append([
                    LoopEvent.create(
                        thread_id=thread_id, sequence=0,
                        event_type=LoopEventType.LOOP_INITIALIZED,
                        payload={"state": EngineState(thread_id=thread_id).to_dict()},
                        correlation_id=thread_id,
                    ),
                    LoopEvent.create(
                        thread_id=thread_id, sequence=1,
                        event_type=LoopEventType.ACTION_ISSUED,
                        payload={"action": gate}, correlation_id=thread_id,
                    ),
                ])
        else:
            thread_id = f"{name}-thread"
            callback = (
                partial(
                    _recovery_interrupt, build_id=build_id, thread_id=thread_id,
                )
                if name == "controlled_recovery" else None
            )
            _create_project(
                root, build_id, design_text=design_text,
                architect_recovery=False,
                single_run_receipt=name == "normal",
                on_architect_issued=callback,
                thread_id=thread_id,
                bound_native_results=True,
                omit_usage_stage=omit_usage[1] if omit_usage and name == omit_usage[0] else None,
            )
            if name == "controlled_recovery":
                finish_resume(root, nonce="b" * 32, exit_code=0)
        scenarios[name] = {
            "root": str(root), "thread_id": thread_id,
            "runtime_evidence": read_runtime_evidence(root, candidate),
            "design_path": "design.md", "design_sha256": design_digest,
        }
        with SQLiteEventStore(root / ".ae-state/events.db", read_only=True) as store:
            scenarios[name]["event_stream_sha256"] = event_stream_sha256(
                store.load_stream(thread_id),
            )
        paths = (["first.jsonl", "second.jsonl"] if name == "controlled_recovery"
                 else ["host-output.jsonl"])
        sessions = (["native-first", "native-second"] if name == "controlled_recovery"
                    else [rejection_session] if name == "structure_rejection"
                    else ["native-thread"])
        if name != "controlled_recovery":
            handles = (
                ("native-architect-action-architect-0",
                 "native-developer-action-developer-0",
                 "native-critic-action-critic-0")
                if name == "normal" else ()
            )
            (root / paths[0]).write_text(
                _codex_output(completed=True, session_id=sessions[0], spawn_handles=handles),
                encoding="utf-8",
            )
        with patch("auto_engineering.host.codex_session_binding.current_build_identity",
                   return_value=build_id):
            for index, session_id in enumerate(sessions):
                CodexAdapterSessionBindingStore(root, f"{index + 1:032x}").bind(session_id)
        scenarios[name]["host_outputs"] = [{
            "path": path,
            "sha256": hashlib.sha256((root / path).read_bytes()).hexdigest(),
            "bytes": (root / path).stat().st_size,
            "source": "codex-cli-jsonl",
        } for path in paths]
    return {
        "schema_version": "1.4", "host": "codex", "build_id": build_id,
        "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "scenarios": scenarios,
    }, archive


def _write_sdist(root: Path, extra: str | None = None) -> None:
    (root / "dist").mkdir(exist_ok=True)
    with tarfile.open(root / "dist/canary.tar.gz", "w:gz") as archive:
        names = ["pyproject.toml", "src/canary_math/counter.py"]
        for name in names + ([extra] if extra else []):
            info = tarfile.TarInfo("canary-1/" + name)
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))


@pytest.mark.parametrize("scenario", ["normal", "controlled_recovery"])
def test_rejects_runtime_tests_in_final_distribution(tmp_path: Path, scenario: str) -> None:
    manifest, archive = _bundle(tmp_path)
    _write_sdist(tmp_path / scenario, ".ae-state/.ae-runtime/lib/tests/test_vendor.py")
    with pytest.raises(L3CoreScenarioError, match="L3_SDIST"):
        validate_l3_core_scenarios(manifest, archive=archive)


def test_three_core_scenarios_are_rederived_without_product_pass(
    tmp_path: Path,
) -> None:
    manifest, archive = _bundle(tmp_path)
    result = validate_l3_core_scenarios(manifest, archive=archive)
    assert result["status"] == "core_scenarios_verified"
    assert "L3" not in result


@pytest.mark.parametrize(("scenario", "stage", "reason"), [
    ("normal", "*", "USAGE_MISSING"),
    ("controlled_recovery", "developer", "USAGE_ACTION_COVERAGE_INCOMPLETE"),
])
def test_host_totals_cannot_replace_action_usage(
    tmp_path: Path, scenario: str, stage: str, reason: str,
) -> None:
    manifest, archive = _bundle(tmp_path, omit_usage=(scenario, stage))
    with pytest.raises(L3CoreScenarioError, match=reason):
        validate_l3_core_scenarios(manifest, archive=archive)


def test_core_bundle_rejects_missing_host_output(tmp_path: Path) -> None:
    manifest, archive = _bundle(tmp_path)
    root = Path(manifest["scenarios"]["structure_rejection"]["root"])
    (root / "host-output.jsonl").unlink()
    with pytest.raises(L3CoreScenarioError, match="L3_HOST_OUTPUT_MISSING"):
        validate_l3_core_scenarios(manifest, archive=archive)


def test_core_bundle_rejects_action_after_terminal(tmp_path: Path) -> None:
    manifest, archive = _bundle(tmp_path)
    scenario = manifest["scenarios"]["normal"]
    root = Path(scenario["root"])
    thread_id = scenario["thread_id"]
    with SQLiteEventStore(root / ".ae-state/events.db") as store:
        stream = store.load_stream(thread_id)
        assert any(event.event_type == LoopEventType.LOOP_COMPLETED for event in stream)
        store.append([LoopEvent.create(
            thread_id=thread_id,
            sequence=stream[-1].sequence + 1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": {"action": "gate", "message_id": "late-action"}},
            correlation_id=thread_id,
        )])
    with pytest.raises(L3CoreScenarioError, match="CANARY_EVENTS_AFTER_TERMINAL"):
        validate_l3_core_scenarios(manifest, archive=archive)


def test_spawn_sender_tracks_current_session_after_resume() -> None:
    events = []
    for session in ("first", "resumed"):
        raw = _codex_output(
            completed=True, session_id=session, spawn_handles=(f"{session}-child",),
        )
        for line in raw.splitlines():
            event = json.loads(line)
            if "item" in event:
                event["item"]["sender_thread_id"] = session
            events.append(json.dumps(event))
    assert _codex_spawn_handles("\n".join(events).encode()) == ("first-child", "resumed-child")


@pytest.mark.parametrize("position", [2, 3])
def test_direct_worker_handle_cannot_override_wrong_sender(position: int) -> None:
    events = [json.loads(line) for line in _codex_output(
        completed=True, spawn_handles=("child",),
    ).splitlines()]
    events[position]["item"]["sender_thread_id"] = "unrelated-session"
    raw = b"\n".join(json.dumps(event).encode() for event in events)
    with pytest.raises(L3HostOutputError, match="L3_CODEX_SPAWN_INVALID"):
        _codex_spawn_handles(raw, wanted={"child"})


def test_codex_spawn_cannot_start_and_finish_in_different_turns() -> None:
    events = _codex_output(completed=True, spawn_handles=("child",)).splitlines()
    events[3:3] = [events[-1], events[1]]
    raw = "\n".join(events).encode()
    assert _codex_jsonl(raw, completed=True) == ("native-thread",)
    with pytest.raises(L3HostOutputError, match="L3_CODEX_SPAWN_INVALID"):
        _codex_spawn_handles(raw)


def test_worker_verification_rejects_output_changed_after_usage_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import l3_core_scenarios

    manifest, archive = _bundle(tmp_path)
    output = Path(manifest["scenarios"]["normal"]["root"]) / "host-output.jsonl"
    original = l3_core_scenarios.validate_l3_host_outputs

    def replace_after_check(*args, **kwargs):
        result = original(*args, **kwargs)
        output.write_bytes(output.read_bytes().replace(b'"input_tokens": 1', b'"input_tokens": 2'))
        return result

    monkeypatch.setattr(l3_core_scenarios, "validate_l3_host_outputs", replace_after_check)
    with pytest.raises(L3CoreScenarioError, match="L3_HOST_OUTPUT_DIGEST_MISMATCH"):
        validate_l3_core_scenarios(manifest, archive=archive)


def test_core_bundle_rejects_unrecorded_native_worker_spawn(
    tmp_path: Path,
) -> None:
    manifest, archive = _bundle(tmp_path)
    normal = manifest["scenarios"]["normal"]
    output = Path(normal["root"]) / "host-output.jsonl"
    events = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    events[-1:-1] = [
        {"type": "item.started", "item": {
            "type": "collab_tool_call", "tool": "spawn_agent",
            "id": "extra-spawn", "status": "in_progress",
            "receiver_thread_ids": [],
        }},
        {"type": "item.completed", "item": {
            "type": "collab_tool_call", "tool": "spawn_agent",
            "id": "extra-spawn", "status": "completed",
            "receiver_thread_ids": ["unexpected-worker"],
        }},
    ]
    raw = "".join(json.dumps(event) + "\n" for event in events).encode()
    output.write_bytes(raw)
    normal["host_outputs"][0]["sha256"] = hashlib.sha256(raw).hexdigest()
    normal["host_outputs"][0]["bytes"] = len(raw)
    with pytest.raises(L3CoreScenarioError, match="L3_CODEX_SPAWN_MISMATCH"):
        validate_l3_core_scenarios(manifest, archive=archive)


def test_core_bundle_rejects_worker_spawn_after_structure_rejection(
    tmp_path: Path,
) -> None:
    manifest, archive = _bundle(tmp_path)
    scenario = manifest["scenarios"]["structure_rejection"]
    output = Path(scenario["root"]) / "host-output.jsonl"
    events = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    events[-1:-1] = [
        {"type": "item.started", "item": {
            "type": "collab_tool_call", "tool": "spawn_agent",
            "id": "forbidden-spawn", "status": "in_progress",
            "receiver_thread_ids": [],
        }},
        {"type": "item.completed", "item": {
            "type": "collab_tool_call", "tool": "spawn_agent",
            "id": "forbidden-spawn", "status": "completed",
            "receiver_thread_ids": ["forbidden-worker"],
        }},
    ]
    raw = "".join(json.dumps(event) + "\n" for event in events).encode()
    output.write_bytes(raw)
    scenario["host_outputs"][0]["sha256"] = hashlib.sha256(raw).hexdigest()
    scenario["host_outputs"][0]["bytes"] = len(raw)
    with pytest.raises(L3CoreScenarioError, match="L3_CODEX_SPAWN_MISMATCH"):
        validate_l3_core_scenarios(manifest, archive=archive)


def test_claude_agent_handles_require_native_task_start() -> None:
    call = {"type": "assistant", "message": {"content": [{
        "type": "tool_use", "name": "Agent", "id": "call-1",
    }]}}
    start = {"type": "system", "subtype": "task_started",
             "task_id": "worker-1", "tool_use_id": "call-1"}
    raw = (json.dumps(call) + "\n" + json.dumps(start) + "\n").encode()
    assert _claude_agent_handles(raw) == ("worker-1",)
    with pytest.raises(L3HostOutputError, match="L3_CLAUDE_AGENT_MISMATCH"):
        _claude_agent_handles((json.dumps(call) + "\n").encode())
    with pytest.raises(L3HostOutputError, match="L3_CLAUDE_AGENT_MISMATCH"):
        _claude_agent_handles((json.dumps(start) + "\n").encode())
    with pytest.raises(L3HostOutputError, match="L3_CLAUDE_AGENT_INVALID"):
        _claude_agent_handles((json.dumps(call) + "\n" +
                               json.dumps(start) + "\n" +
                               json.dumps(start) + "\n").encode())


def test_claude_send_message_to_existing_agent_is_not_new_spawn() -> None:
    launch = {"type": "assistant", "message": {"content": [{
        "type": "tool_use", "name": "Agent", "id": "call-launch",
    }]}}
    first = {"type": "system", "subtype": "task_started",
             "task_id": "worker-1", "tool_use_id": "call-launch"}
    followup = {"type": "assistant", "message": {"content": [{
        "type": "tool_use", "name": "SendMessage", "id": "call-message",
        "input": {"to": "worker-1", "recipient": "worker-1", "type": "message"},
    }]}}
    second = {"type": "system", "subtype": "task_started",
              "task_id": "worker-1", "tool_use_id": "call-message"}
    raw = "".join(json.dumps(item) + "\n" for item in (
        launch, first, followup, second,
    )).encode()
    assert _claude_agent_handles(raw) == ("worker-1",)
    continuation = "".join(json.dumps(item) + "\n" for item in (
        followup, second,
    )).encode()
    assert _claude_agent_handles(
        continuation, known_handles=frozenset({"worker-1"}),
    ) == ()
    with pytest.raises(L3HostOutputError, match="L3_CLAUDE_AGENT_MISMATCH"):
        _claude_agent_handles(continuation)


def test_three_host_outputs_are_rechecked_without_desktop_claim(tmp_path: Path) -> None:
    manifest, _archive = _bundle(tmp_path)
    roots = {name: Path(item["root"]) for name, item in manifest["scenarios"].items()}
    outputs = validate_l3_host_outputs(
        manifest, roots=roots, expected_build_id=manifest["build_id"],
    )
    assert [len(outputs[name]) for name in (
        "normal", "structure_rejection", "controlled_recovery",
    )] == [1, 1, 2]


def test_codex_host_output_rejects_missing_hook_session_binding(tmp_path: Path) -> None:
    manifest, _archive = _bundle(tmp_path)
    root = Path(manifest["scenarios"]["normal"]["root"])
    (root / ".ae-state/host-runtime/codex-session-bindings" / f"{1:032x}.json").unlink()
    roots = {name: Path(item["root"]) for name, item in manifest["scenarios"].items()}
    with pytest.raises(L3HostOutputError, match="L3_CODEX_SESSION_BINDING"):
        validate_l3_host_outputs(
            manifest, roots=roots, expected_build_id=manifest["build_id"],
        )


def test_codex_output_accepts_multiple_bound_sessions() -> None:
    raw = (
        _codex_output(completed=True, session_id="first")
        + _codex_output(completed=True, session_id="second")
    ).encode()
    assert _codex_jsonl(raw, completed=True) == ("first", "second")


def test_core_bundle_accepts_bound_normal_auto_resume_sessions(tmp_path: Path) -> None:
    manifest, archive = _bundle(tmp_path)
    item = manifest["scenarios"]["normal"]
    root = Path(item["root"])
    raw = (
        _codex_output(
            completed=True, session_id="native-thread",
            spawn_handles=("native-architect-action-architect-0",
                           "native-developer-action-developer-0",
                           "native-critic-action-critic-0"),
        )
        + _codex_output(completed=True, session_id="native-resume")
    ).encode()
    (root / "host-output.jsonl").write_bytes(raw)
    item["host_outputs"][0].update({
        "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
    })
    with patch("auto_engineering.host.codex_session_binding.current_build_identity",
               return_value=manifest["build_id"]):
        CodexAdapterSessionBindingStore(root, f"{3:032x}").bind("native-resume")
    assert validate_l3_core_scenarios(manifest, archive=archive)["status"] == (
        "core_scenarios_verified"
    )


@pytest.mark.parametrize("session", ["native-thread", "native-first", "native-second"])
def test_codex_rejects_reused_session_across_independently_bound_projects(
    tmp_path: Path, session: str,
) -> None:
    manifest, _archive = _bundle(tmp_path, rejection_session=session)
    roots = {name: Path(item["root"]) for name, item in manifest["scenarios"].items()}
    with pytest.raises(L3HostOutputError, match="L3_CODEX_SESSION_REUSED"):
        validate_l3_host_outputs(
            manifest, roots=roots, expected_build_id=manifest["build_id"],
        )


@pytest.mark.parametrize("legacy", [False, True])
def test_codex_rejects_session_without_matching_hook_build(
    tmp_path: Path, legacy: bool,
) -> None:
    manifest, _archive = _bundle(tmp_path)
    roots = {name: Path(item["root"]) for name, item in manifest["scenarios"].items()}
    store = CodexAdapterSessionBindingStore(roots["controlled_recovery"], f"{2:032x}")
    payload = json.loads(store.path.read_text())
    if legacy:
        payload["schema_version"] = "1.0"
        payload.pop("build_id", None)
    else:
        payload["build_id"] = "older-build"
    store.path.write_text(json.dumps(payload))
    assert store.load() == "native-second"
    with pytest.raises(L3HostOutputError, match="L3_CODEX_SESSION_BINDING_INVALID"):
        validate_l3_host_outputs(
            manifest, roots=roots, expected_build_id=manifest["build_id"],
        )


def test_codex_host_output_rejects_mismatched_hook_session_binding(
    tmp_path: Path,
) -> None:
    manifest, _archive = _bundle(tmp_path)
    root = Path(manifest["scenarios"]["normal"]["root"])
    binding = root / ".ae-state/host-runtime/codex-session-bindings" / f"{1:032x}.json"
    payload = json.loads(binding.read_text(encoding="utf-8"))
    payload["session_id"] = "other-session"
    binding.write_text(json.dumps(payload), encoding="utf-8")
    roots = {name: Path(item["root"]) for name, item in manifest["scenarios"].items()}
    with pytest.raises(L3HostOutputError, match="L3_CODEX_SESSION_BINDING_MISMATCH"):
        validate_l3_host_outputs(
            manifest, roots=roots, expected_build_id=manifest["build_id"],
        )


@pytest.mark.parametrize("problem", [
    "missing_output", "digest_changed", "wrong_recovery_path", "wrong_source",
    "missing_terminal", "bad_jsonl", "missing_usage",
])
def test_host_output_recheck_rejects_missing_or_changed_sources(
    tmp_path: Path, problem: str,
) -> None:
    manifest, _archive = _bundle(tmp_path)
    scenarios = manifest["scenarios"]
    normal = scenarios["normal"]
    recovery = scenarios["controlled_recovery"]
    root = Path(normal["root"])
    if problem == "missing_output":
        (root / normal["host_outputs"][0]["path"]).unlink()
    elif problem == "digest_changed":
        normal["host_outputs"][0]["sha256"] = "0" * 64
    elif problem == "wrong_recovery_path":
        recovery["host_outputs"].reverse()
    elif problem == "wrong_source":
        normal["host_outputs"][0]["source"] = "codex-desktop"
    elif problem in {"missing_terminal", "bad_jsonl", "missing_usage"}:
        data = (_codex_output(completed=False) if problem == "missing_terminal"
                else "not-json\n" if problem == "bad_jsonl"
                else ''.join(json.dumps(event) + "\n" for event in [
                    {"type": "thread.started", "thread_id": "native-thread"},
                    {"type": "turn.started"}, {"type": "turn.completed"},
                ]))
        (root / "host-output.jsonl").write_text(data, encoding="utf-8")
        normal["host_outputs"][0]["sha256"] = hashlib.sha256(data.encode()).hexdigest()
        normal["host_outputs"][0]["bytes"] = len(data.encode())
    roots = {name: Path(item["root"]) for name, item in scenarios.items()}
    with pytest.raises(L3HostOutputError):
        validate_l3_host_outputs(
            manifest, roots=roots, expected_build_id=manifest["build_id"],
        )


@pytest.mark.parametrize("missing_source", ["normal", "first_recovery"])
def test_claude_host_output_requires_raw_attempt_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing_source: str,
) -> None:
    from scripts.collect_l3_scenarios import _output_claim

    roots = {name: tmp_path / name for name in (
        "normal", "structure_rejection", "controlled_recovery",
    )}
    for root in roots.values():
        root.mkdir()
    monkeypatch.setattr(
        "scripts.l3_host_output.validate_two_run_chain",
        lambda root, expected_build_id: {
            "host_outputs": ["first.jsonl", "second.jsonl"],
        },
    )
    result_line = json.dumps({
        "type": "result", "total_cost_usd": 0.01,
        "usage": {"input_tokens": 1, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 0, "output_tokens": 1},
    }) + "\n"
    scenarios = {}
    for name, root in roots.items():
        files = (["first.jsonl", "second.jsonl"] if name == "controlled_recovery"
                 else ["output.jsonl"])
        entries = []
        for index, file in enumerate(files):
            raw = result_line.encode()
            (root / file).write_bytes(raw)
            (root / f"{file}.attempts.json").write_text(json.dumps({
                "schema_version": "1.0", "output_bytes": len(raw),
                "output_sha256": hashlib.sha256(raw).hexdigest(),
                "attempts": [{
                    "index": 0, "state": "finished", "start": 0,
                    "end": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                    "exit_code": 130 if name == "controlled_recovery" and index == 0 else 0,
                }],
            }), encoding="utf-8")
            entries.append(_output_claim(root, root / file, host="claude-code"))
        scenarios[name] = {"host_outputs": entries}
    manifest = {"host": "claude-code", "scenarios": scenarios}
    assert len(validate_l3_host_outputs(
        manifest, roots=roots, expected_build_id="build",
    )["controlled_recovery"]) == 2
    if missing_source == "normal":
        name, file, entry_index = "normal", "output.jsonl", 0
    else:
        name, file, entry_index = "controlled_recovery", "first.jsonl", 0
    attempt = roots[name] / f"{file}.attempts.json"
    changed = json.loads(attempt.read_bytes())
    changed["attempts"][0]["exit_code"] = 42
    attempt.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(L3HostOutputError, match="L3_HOST_ATTEMPT_DIGEST_MISMATCH"):
        validate_l3_host_outputs(manifest, roots=roots, expected_build_id="build")
    (roots[name] / file).write_text("{}\n", encoding="utf-8")
    raw = (roots[name] / file).read_bytes()
    payload = json.loads(attempt.read_text(encoding="utf-8"))
    payload["output_bytes"] = len(raw)
    payload["output_sha256"] = hashlib.sha256(raw).hexdigest()
    payload["attempts"][0]["end"] = len(raw)
    payload["attempts"][0]["sha256"] = hashlib.sha256(raw).hexdigest()
    attempt.write_text(json.dumps(payload), encoding="utf-8")
    scenarios[name]["host_outputs"][entry_index] = _output_claim(
        roots[name], roots[name] / file, host="claude-code",
    )
    with pytest.raises(L3HostOutputError, match="CLAUDE_ATTEMPT_RESULT_MISSING"):
        validate_l3_host_outputs(
            manifest, roots=roots, expected_build_id="build",
        )


@pytest.mark.parametrize("scenario", ["normal", "controlled_recovery"])
def test_core_scenarios_reject_missing_runtime_build_preflight(
    tmp_path: Path, scenario: str,
) -> None:
    manifest, archive = _bundle(tmp_path)
    root = Path(manifest["scenarios"][scenario]["root"])
    (root / ".ae-state/product-evidence/build-identity.json").unlink()
    with pytest.raises(L3CoreScenarioError, match="RUNTIME_PREFLIGHT_MISSING"):
        validate_l3_core_scenarios(manifest, archive=archive)


def test_core_scenarios_reject_wrong_runtime_build_identity(tmp_path: Path) -> None:
    manifest, archive = _bundle(tmp_path)
    root = Path(manifest["scenarios"]["normal"]["root"])
    identity = root / ".ae-state/product-evidence/build-identity.json"
    payload = json.loads(identity.read_text(encoding="utf-8"))
    payload["build_id"] = "wrong-build"
    identity.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(L3CoreScenarioError, match="RUNTIME_PREFLIGHT_MISMATCH"):
        validate_l3_core_scenarios(manifest, archive=archive)


def test_core_scenarios_reject_missing_normal_run_receipt(tmp_path: Path) -> None:
    manifest, archive = _bundle(tmp_path)
    root = Path(manifest["scenarios"]["normal"]["root"])
    (root / ".ae-state/product-evidence/adapter-run.json").unlink()
    with pytest.raises(L3CoreScenarioError, match="ADAPTER_RUN_RECEIPT_MISSING"):
        validate_l3_core_scenarios(manifest, archive=archive)


@pytest.mark.parametrize("file", ["build-identity.json", "adapter-run.json"])
def test_core_scenarios_reject_missing_structure_host_start(
    tmp_path: Path, file: str,
) -> None:
    manifest, archive = _bundle(tmp_path)
    root = Path(manifest["scenarios"]["structure_rejection"]["root"])
    (root / ".ae-state/product-evidence" / file).unlink()
    with pytest.raises(L3CoreScenarioError):
        validate_l3_core_scenarios(manifest, archive=archive)


@pytest.mark.parametrize("problem", [
    "missing_recovery", "wrong_archive", "changed_negative_design",
    "removed_stop_report", "wrong_recovery_thread",
    "tampered_stop_report", "duplicate_recovery_action", "normal_without_wait",
    "removed_native_capture",
])
def test_core_bundle_rejects_missing_or_mixed_scenario_facts(
    tmp_path: Path, problem: str,
) -> None:
    manifest, archive = _bundle(tmp_path)
    scenarios = manifest["scenarios"]
    recovery = scenarios["controlled_recovery"]
    negative = scenarios["structure_rejection"]
    if problem == "missing_recovery":
        del scenarios["controlled_recovery"]
    elif problem == "wrong_archive":
        manifest["archive_sha256"] = "f" * 64
    elif problem == "changed_negative_design":
        Path(negative["root"], "design.md").write_text("# changed\n")
    elif problem == "removed_stop_report":
        Path(recovery["root"], ".ae-state/product-evidence/adapter-interrupt.json").unlink()
    elif problem == "tampered_stop_report":
        interrupt = json.loads(Path(
            recovery["root"], ".ae-state/product-evidence/adapter-interrupt.json",
        ).read_text())
        report = Path(recovery["root"], interrupt["stop_report_path"])
        report.write_bytes(report.read_bytes() + b"\n")
    elif problem == "duplicate_recovery_action":
        database = Path(recovery["root"], ".ae-state/events.db")
        with SQLiteEventStore(database) as store:
            stream = store.load_stream(recovery["thread_id"])
            action = next(
                event.to_dict()["payload"]["action"] for event in stream
                if event.event_type is LoopEventType.ACTION_ISSUED
                and event.to_dict()["payload"]["action"].get("stage") == "architect"
            )
            store.append([LoopEvent.create(
                thread_id=recovery["thread_id"], sequence=len(stream),
                event_type=LoopEventType.ACTION_ISSUED,
                payload={"action": action},
                correlation_id=recovery["thread_id"],
            )])
    elif problem == "normal_without_wait":
        observations = Path(
            scenarios["normal"]["root"],
            ".ae-state/host-runtime/worker-observations",
        )
        for record_path in observations.glob("*.json"):
            record = json.loads(record_path.read_text())
            record["wait_attempt"] = 0
            record_path.write_text(json.dumps(record))
    elif problem == "removed_native_capture":
        native_root = Path(
            scenarios["normal"]["root"],
            ".ae-state/host-runtime/native-results",
        )
        next(native_root.glob("*.capture.json")).unlink()
    else:
        recovery["thread_id"] = "invented-thread"
    with pytest.raises(L3CoreScenarioError):
        validate_l3_core_scenarios(manifest, archive=archive)
