"""Codex Hook schema、stdin 和事件归一化测试。"""

from __future__ import annotations

import json
import re
import subprocess
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[1]
EVENTS = {
    "SessionStart", "PreToolUse", "PostToolUse", "Stop", "SessionEnd",
    "SubagentStop",
}


def _active_lease(action_id: str = "action-1") -> SimpleNamespace:
    return SimpleNamespace(
        action_message_id=action_id,
        disposition="CONTINUE",
        execution_generation=1,
        fencing_token="a" * 64,
    )


def _load_hooks(path: Path) -> dict[str, object]:
    return json.loads(path.read_text())


def _pre_wait(codex_hooks: object, tmp_path: Path, targets: list[str]) -> None:
    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse", "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": targets, "timeout_ms": 300_000},
    })), output) == 0
    response = json.loads(output.getvalue())
    assert response.get("hookSpecificOutput", {}).get("permissionDecision") != "deny"


def _native_result_ref(action_id: str, worker_id: str, generation: int = 1) -> str:
    from auto_engineering.host.path_contract import worker_native_result_path

    return worker_native_result_path(action_id, worker_id, generation)


def test_codex_native_response_rejects_duplicate_worker_identity_fields() -> None:
    from auto_engineering.host.codex_native_result import native_ids

    raw = (
        b'{"receiver_thread_ids":["worker-first"],'
        b'"receiver_thread_ids":["worker-second"]}'
    )

    assert native_ids(raw) == set()


def test_codex_native_response_rejects_duplicate_wait_state_fields() -> None:
    from auto_engineering.host.codex_native_result import completed_body

    raw = (
        b'{"agents_states":{"worker-1":'
        b'{"completed":"first","completed":"second"}}}'
    )

    assert completed_body(raw, "worker-1") is None


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_codex_native_response_rejects_non_standard_json_numbers(
    constant: str,
) -> None:
    from auto_engineering.host.codex_native_result import native_ids

    raw = f'{{"receiver_thread_ids":["worker-1"],"value":{constant}}}'.encode()

    assert native_ids(raw) == set()


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_shared_native_json_parser_rejects_non_standard_numbers(
    constant: str,
) -> None:
    from auto_engineering.host.worker_native_result_parser import load_native_worker_json

    with pytest.raises(ValueError):
        load_native_worker_json(f'{{"payload":{{"amount":{constant}}}}}')


def test_invalid_codex_wait_response_does_not_refresh_worker_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.worker_observation import observation_relative_path

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "native_launch_prompt": "native-prompt",
        "worker_observation": {
            "mode": "native_wait", "wait_timeout_ms": 300_000, "max_waits": 3,
        },
        "native_result_path": _native_result_ref("action-1", "developer-0"),
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    _record_spawn(
        codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1",
    )
    _pre_wait(codex_hooks, tmp_path, ["agent-1"])
    observation = tmp_path / observation_relative_path(
        "action-1", "developer-0", 1,
    )
    before = json.loads(observation.read_text(encoding="utf-8"))
    native_result = tmp_path / str(worker["native_result_path"])

    output = StringIO()
    raw_response = (
        '{"agents_states":{"agent-1":'
        '{"completed":"first","completed":"second"}}}'
    )
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "tool_name": "wait",
        "tool_input": {"receiver_thread_ids": ["agent-1"]},
        "tool_response": raw_response,
    })), output) == 0

    after = json.loads(observation.read_text(encoding="utf-8"))
    assert after == before
    assert not native_result.exists()


def _record_spawn(
    codex_hooks: object,
    tmp_path: Path,
    worker: dict[str, object],
    *,
    action_id: str,
    handle: str,
) -> None:
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token

    worker["fencing_token"] = worker_fencing_token(
        action_id, str(worker["worker_id"]), int(worker["execution_generation"]),
    )
    assert codex_hooks._record_codex_spawn_observation(
        tmp_path, worker, native_worker_handle=handle,
    )


def test_plugin_hooks_use_codex_matcher_handler_schema() -> None:
    config = _load_hooks(ROOT / "hooks-codex.json")
    hooks = config["hooks"]

    assert isinstance(hooks, dict)
    assert set(hooks) == EVENTS
    for event_name, groups in hooks.items():
        assert isinstance(groups, list)
        assert groups
        for group in groups:
            assert isinstance(group, dict)
            handlers = group["hooks"]
            assert isinstance(handlers, list)
            assert handlers
            assert handlers[0]["type"] == "command"
            assert "$PLUGIN_ROOT/hooks/codex-hook.sh" in handlers[0]["command"]
            assert handlers[0]["command"].endswith(f" {event_name}")


def test_plugin_hook_matchers_are_valid_codex_regexes() -> None:
    """Codex matcher 必须是可编译的正则，避免版本相关的通配符歧义。"""

    config = _load_hooks(ROOT / "hooks-codex.json")
    hooks = config["hooks"]

    assert isinstance(hooks, dict)
    for groups in hooks.values():
        assert isinstance(groups, list)
        for group in groups:
            assert isinstance(group, dict)
            matcher = group.get("matcher")
            if isinstance(matcher, str):
                assert matcher != "*"
                re.compile(matcher)


def test_project_hooks_use_workspace_handler_path() -> None:
    config = _load_hooks(ROOT / ".codex" / "hooks.json")
    hooks = config["hooks"]

    assert isinstance(hooks, dict)
    assert set(hooks) == EVENTS
    commands = [
        (event_name, handler["command"])
        for event_name, groups in hooks.items()
        for group in groups
        for handler in group["hooks"]
    ]
    assert commands
    assert all(
        command == f'"$(git rev-parse --show-toplevel)/hooks/codex-hook.sh" {event_name}'
        for event_name, command in commands
    )


def test_normalizes_codex_pre_tool_event(tmp_path: Path) -> None:
    from auto_engineering.host.codex_hooks import normalize_codex_event

    event = normalize_codex_event({
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {"command": "git status"},
        "session_id": "session-1",
    })

    assert event.event == "pre_tool"
    assert event.platform == "codex"
    assert event.tool == "Bash"
    assert event.file_path is None
    assert event.project_root == tmp_path.resolve()
    assert event.raw["session_id"] == "session-1"


def test_session_start_binds_real_codex_session_to_adapter_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hook_dispatch
    from auto_engineering.host.codex_session_binding import (
        CodexAdapterSessionBindingStore,
    )

    run_id = "a" * 32
    monkeypatch.setenv("AE_HOST_ADAPTER_ACTIVE", "1")
    monkeypatch.setenv("AE_HOST_ADAPTER_SESSION_RUN_ID", run_id)
    output = StringIO()

    assert codex_hook_dispatch.main(StringIO(json.dumps({
        "hook_event_name": "SessionStart",
        "cwd": str(tmp_path),
        "session_id": "real-codex-session",
        "source": "startup",
    })), output) == 0

    assert CodexAdapterSessionBindingStore(tmp_path, run_id).load() == "real-codex-session"


def test_session_start_does_not_write_adapter_binding_for_regular_codex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hook_dispatch
    from auto_engineering.host.codex_session_binding import (
        CodexAdapterSessionBindingStore,
        CodexSessionBindingError,
    )

    run_id = "b" * 32
    monkeypatch.delenv("AE_HOST_ADAPTER_ACTIVE", raising=False)
    monkeypatch.setenv("AE_HOST_ADAPTER_SESSION_RUN_ID", run_id)
    output = StringIO()

    assert codex_hook_dispatch.main(StringIO(json.dumps({
        "hook_event_name": "SessionStart",
        "cwd": str(tmp_path),
        "session_id": "desktop-codex-session",
        "source": "startup",
    })), output) == 0

    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_MISSING"):
        CodexAdapterSessionBindingStore(tmp_path, run_id).load()


def test_normalizes_codex_file_path(tmp_path: Path) -> None:
    from auto_engineering.host.codex_hooks import normalize_codex_event

    event = normalize_codex_event({
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "tool_name": "apply_patch",
        "tool_input": {"file_path": "src/app.py"},
    })

    assert event.event == "post_tool"
    assert event.file_path == "src/app.py"


def test_normalizes_codex_subagent_stop_event(tmp_path: Path) -> None:
    from auto_engineering.host.codex_hooks import normalize_codex_event

    event = normalize_codex_event({
        "hook_event_name": "SubagentStop",
        "cwd": str(tmp_path),
        "session_id": "session-1",
        "agent_id": "agent-1",
    })

    assert event.event == "subagent_stop"
    assert event.platform == "codex"


def test_codex_subagent_stop_persists_unique_terminal_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 2,
        "fencing_token": worker_fencing_token("action-1", "developer-0", 2),
        "native_result_path": _native_result_ref("action-1", "developer-0"),
    }
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text('{"receiver_thread_ids":["agent-1"]}', encoding="utf-8")
    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="codex", host_session_id="session-1", build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        execution_generation=2,
    ))
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )

    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "SubagentStop", "cwd": str(tmp_path),
        "session_id": "session-1", "agent_id": "agent-1",
        "last_agent_message": "not a business outcome",
    })), output) == 0

    observation = json.loads(
        (tmp_path / ".ae-state/host-runtime/worker-observations/"
         "action-1-developer-0-g2.json").read_text(encoding="utf-8")
    )
    assert observation["native_status"] == "completed"
    assert observation["native_worker_handle"] == "agent-1"
    assert observation["owner_known"] is True
    assert "last_agent_message" not in observation
    assert "终态观察已固化" in json.loads(output.getvalue())["systemMessage"]


@pytest.mark.parametrize("case", ["valid", "wrong_worker", "wrong_session", "plain", "stale"])
def test_subagent_stop_captures_only_bound_original_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.codex_subagent_stop import capture_codex_subagent_stop
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    ref = _native_result_ref("action", "developer-0")
    worker = {
        "worker_id": "developer-0", "execution_generation": 1, "native_worker_handle": "agent",
        "fencing_token": worker_fencing_token("action", "developer-0", 1), "native_result_path": ref,
    }
    HostRunLeaseStore(tmp_path).save(HostRunLease(
        "1.0", "thread", "action", "codex", "session", "build", "CONTINUE", True, False,
        execution_generation=2 if case == "stale" else 1,
    ))
    monkeypatch.setattr("auto_engineering.host.native_launch_guard.active_native_workers",
                        lambda **_: [worker])
    raw = '  {"worker_id":"developer-0", "status":"completed", "payload":{}, "summary":"成功"}\n'
    capture_codex_subagent_stop({
        "cwd": str(tmp_path), "agent_id": "agent",
        "session_id": "other" if case == "wrong_session" else "session",
        "last_assistant_message": "completed" if case == "plain" else
        raw.replace("developer-0", "other") if case == "wrong_worker" else raw,
    })
    if case == "valid":
        assert (tmp_path / ref).read_bytes() == raw.encode()
        assert (tmp_path / (ref + ".capture.json")).is_file()
    else:
        assert not (tmp_path / ref).exists()


def test_codex_subagent_stop_fails_closed_for_ambiguous_worker_or_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    workers = [
        {
            "worker_id": f"developer-{index}",
            "execution_generation": 1,
            "fencing_token": f"{index + 1:x}" * 64,
            "native_result_path": f".ae-state/host-runtime/native-results/{index}.json",
        }
        for index in range(2)
    ]
    for worker in workers:
        path = tmp_path / str(worker["native_result_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"receiver_thread_ids":["agent-1"]}', encoding="utf-8")
    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="codex", host_session_id="session-1", build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        execution_generation=1,
    ))
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: workers,
    )

    for session_id in ("session-1", "other-session"):
        output = StringIO()
        assert codex_hooks.main(StringIO(json.dumps({
            "hook_event_name": "SubagentStop", "cwd": str(tmp_path),
            "session_id": session_id, "agent_id": "agent-1",
        })), output) == 0

    observations = tmp_path / ".ae-state/host-runtime/worker-observations"
    assert not observations.exists()


def test_codex_subagent_stop_uses_exact_stopped_owner_context_after_lease_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.subagent_stop_observation import (
        StoppedOwnerWorkerContext,
    )

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 3,
        "fencing_token": worker_fencing_token("action-1", "developer-0", 3),
        "native_result_path": ".ae-state/host-runtime/native-results/developer.json",
    }
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text('{"receiver_thread_ids":["agent-late"]}', encoding="utf-8")
    context = StoppedOwnerWorkerContext(
        thread_id="thread-1",
        action_message_id="action-1",
        build_id="build-1",
        execution_generation=3,
        workers=(worker,),
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: None,
    )
    monkeypatch.setattr(
        "auto_engineering.host.subagent_stop_observation.stopped_owner_worker_context",
        lambda *_args, **_kwargs: context,
    )
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: (_ for _ in ()).throw(AssertionError("must not require a cleared lease")),
    )

    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "SubagentStop", "cwd": str(tmp_path),
        "session_id": "old-owner", "agent_id": "agent-late",
    })), output) == 0

    observation = json.loads(
        (tmp_path / ".ae-state/host-runtime/worker-observations/"
         "action-1-developer-0-g3.json").read_text(encoding="utf-8")
    )
    assert observation["native_status"] == "completed"
    assert observation["native_worker_handle"] == "agent-late"


def test_codex_pre_tool_dispatch_emits_host_blocking_contract(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from auto_engineering.host.codex_hook_dispatch import main
    from auto_engineering.host.native_launch_guard import NativeLaunchGuardError

    def blocked(*args: object, **kwargs: object) -> None:
        raise NativeLaunchGuardError("AE_STATE_MUTATION_FORBIDDEN")

    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.guard_active_native_tool_call",
        blocked,
    )
    output = StringIO()
    assert main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {"command": "printf x > .ae-state/events.db"},
    })), output) == 0

    payload = json.loads(output.getvalue())
    assert set(payload) == {"systemMessage", "hookSpecificOutput"}
    assert payload["hookSpecificOutput"] == {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": payload["systemMessage"],
    }


def test_codex_pre_tool_dispatch_emits_explicit_allow_contract(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from auto_engineering.host.codex_hook_dispatch import main

    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.guard_active_native_tool_call",
        lambda *args, **kwargs: None,
    )
    output = StringIO()
    assert main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {"command": "git status"},
    })), output) == 0

    payload = json.loads(output.getvalue())
    assert payload == {"systemMessage": "Auto-Engineering Hook 已安全跳过"}


def test_codex_post_tool_records_spawn_handle_without_native_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.worker_observation import observation_relative_path

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": worker_fencing_token("action-1", "developer-0", 1),
        "native_launch_prompt": "native-prompt",
        "native_result_path": ".ae-state/host-runtime/native-results/developer.json",
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    raw = '{"receiver_thread_ids":["agent-1"],"agents_states":{"agent-1":"pending"}}'
    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "tool_name": "multi_agent_v1__spawn_agent",
        "tool_input": {"prompt": "native-prompt"},
        "tool_response": raw,
    })), output) == 0
    path = tmp_path / str(worker["native_result_path"])
    assert not path.exists()
    observation = tmp_path / observation_relative_path("action-1", "developer-0", 1)
    record = json.loads(observation.read_text(encoding="utf-8"))
    assert record["native_worker_handle"] == "agent-1"
    assert record["native_status"] == "running"
    assert record["wait_attempt"] == 0
    assert "启动事实已固化" in json.loads(output.getvalue())["systemMessage"]


def test_codex_spawn_agent_keeps_handle_out_of_native_result_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.worker_observation import observation_relative_path

    worker = {
        "worker_id": "architect-0",
        "execution_generation": 1,
        "fencing_token": worker_fencing_token("action-1", "architect-0", 1),
        "native_launch_prompt": "native-prompt",
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000, "max_waits": 3},
        "native_result_path": _native_result_ref("action-1", "architect-0"),
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    output = StringIO()

    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "tool_name": "spawn_agent",
        "tool_input": {"prompt": "native-prompt"},
        "tool_response": '{"agent_id":"agent-1","nickname":"Aristotle"}',
    })), output) == 0

    native_result = tmp_path / str(worker["native_result_path"])
    observation = tmp_path / observation_relative_path("action-1", "architect-0", 1)
    assert not native_result.exists()
    record = json.loads(observation.read_text(encoding="utf-8"))
    assert record == {
        "schema_version": "1.1",
        "action_message_id": "action-1",
        "worker_id": "architect-0",
        "execution_generation": 1,
        "fencing_token": worker["fencing_token"],
        "observed_at": record["observed_at"],
        "native_status": "running",
        "wait_attempt": 0,
        "owner_known": True,
        "native_worker_handle": "agent-1",
        "host_fencing_token": "a" * 64,
    }
    assert "启动事实已固化" in json.loads(output.getvalue())["systemMessage"]

    pre_output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "wait",
        "tool_input": {"receiver_thread_ids": ["agent-1"], "timeout_ms": 300_000},
    })), pre_output) == 0
    record = json.loads(observation.read_text(encoding="utf-8"))
    assert record["native_status"] == "wait_pending"
    assert record["wait_attempt"] == 1
    assert record["native_worker_handle"] == "agent-1"

    completed_body = '{"worker_id":"architect-0","status":"completed"}'
    post_output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "tool_name": "wait",
        "tool_input": {"receiver_thread_ids": ["agent-1"], "timeout_ms": 300_000},
        "tool_response": json.dumps({
            "agents_states": {
                "agent-1": {"status": "completed", "message": completed_body},
            },
        }),
    })), post_output) == 0
    assert native_result.read_bytes() == completed_body.encode("utf-8")
    record = json.loads(observation.read_text(encoding="utf-8"))
    assert record["native_status"] == "completed"
    assert record["wait_attempt"] == 1
    assert record["native_worker_handle"] == "agent-1"


@pytest.mark.parametrize("reply, expected", [
    ({"receiver_thread_ids": ["agent-1"]}, "agent-1"),
    ({"task_name": "/root/architect_0"}, "/root/architect_0"),
    ({"task_name": "/root/other"}, None),
    ({"task_name": "/root/other/architect_0"}, None),
    ({"task_name": "/root/architect_0", "agent_id": "other"}, None),
])
def test_codex_post_tool_recognizes_native_spawn_agent_tool_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    reply: dict[str, object], expected: str | None,
) -> None:
    """当前 Codex Hook 的 spawn_agent 名称也必须固化 Worker 句柄。"""

    from auto_engineering.host import codex_hooks
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.worker_observation import observation_relative_path

    worker = {
        "worker_id": "architect-0",
        "execution_generation": 1,
        "fencing_token": worker_fencing_token("action-1", "architect-0", 1),
        "native_launch_prompt": "native-prompt",
        "native_result_path": ".ae-state/host-runtime/native-results/architect.json",
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    output = StringIO()

    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "tool_name": "spawn_agent",
        "tool_input": (
            {"message": "native-prompt", "task_name": "architect_0"}
            if "task_name" in reply else {"prompt": "native-prompt"}
        ),
        "tool_response": reply,
    })), output) == 0

    path = tmp_path / str(worker["native_result_path"])
    assert not path.exists()
    observation = tmp_path / observation_relative_path("action-1", "architect-0", 1)
    if expected is None:
        assert not observation.exists()
        assert "无法绑定" in json.loads(output.getvalue())["systemMessage"]
    else:
        record = json.loads(observation.read_text(encoding="utf-8"))
        assert record["native_worker_handle"] == expected
        assert record["native_status"] == "running"
        if expected == "/root/architect_0":
            worker["worker_observation"] = {"max_waits": 3, "wait_timeout_ms": 300_000}
            wait = {
                "tool_name": "collaboration.wait_agent", "cwd": str(tmp_path),
                "tool_input": {"timeout_ms": 300_000},
            }
            reserve = codex_hooks._reserve_codex_pre_wait
            assert not reserve({**wait, "tool_input": {"targets": []}}, tmp_path)[0]
            assert reserve(wait, tmp_path)[0]
            assert not reserve(wait, tmp_path)[0]
            assert codex_hooks.main(StringIO(json.dumps({
                **wait, "hook_event_name": "PostToolUse",
                "tool_response": {"message": "Wait completed.", "timed_out": False},
            })), StringIO()) == 0
            after = json.loads(observation.read_text(encoding="utf-8"))
            assert after["native_status"] == "running"
            assert after["wait_attempt"] == 1
            assert not path.exists()


def test_codex_post_tool_persists_only_target_completed_body_byte_for_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": "a" * 64,
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
        "native_result_path": _native_result_ref("action-1", "developer-0"),
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    path = tmp_path / str(worker["native_result_path"])
    _record_spawn(codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1")
    _pre_wait(codex_hooks, tmp_path, ["agent-1"])
    completed = '{"worker_id":"developer-0","status":"completed"}'
    wait_raw = json.dumps({"status": {"agent-1": {"completed": completed}}})
    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["agent-1"]}, "tool_response": wait_raw,
    })), output) == 0
    assert path.read_bytes() == completed.encode()
    assert "完成证据已固化" in json.loads(output.getvalue())["systemMessage"]


def test_codex_post_tool_recognizes_flattened_native_wait_agent_tool_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当前 Codex Hook 的 wait_agent 名称也必须固化原生回包。"""

    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": "c" * 64,
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
        "native_result_path": _native_result_ref("action-1", "developer-0"),
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    path = tmp_path / str(worker["native_result_path"])
    _record_spawn(codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1")
    pre_output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse", "cwd": str(tmp_path),
        "tool_name": "multi_agent_v1wait_agent",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
    })), pre_output) == 0
    assert json.loads(pre_output.getvalue()).get(
        "hookSpecificOutput", {}
    ).get("permissionDecision") != "deny"
    completed = '{"worker_id":"developer-0","status":"completed"}'
    wait_raw = json.dumps({"status": {"agent-1": {"completed": completed}}})
    output = StringIO()

    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "tool_name": "multi_agent_v1wait_agent",
        "tool_input": {"targets": ["agent-1"]}, "tool_response": wait_raw,
    })), output) == 0

    assert path.read_bytes() == completed.encode()
    observation = (
        tmp_path / ".ae-state/host-runtime/worker-observations/"
        "action-1-developer-0-g1.json"
    )
    assert observation.is_file()


def test_codex_wait_alias_records_intent_and_completed_native_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex 的实际 tool_name=wait 必须走完整 Pre/Post Hook 证据链。"""

    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "architect-0",
        "execution_generation": 1,
        "fencing_token": "d" * 64,
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
        "native_result_path": _native_result_ref("action-1", "architect-0"),
    }
    native_path = tmp_path / str(worker["native_result_path"])
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    _record_spawn(codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1")

    pre_output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse", "cwd": str(tmp_path),
        "tool_name": "wait",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
    })), pre_output) == 0
    observation_path = (
        tmp_path / ".ae-state/host-runtime/worker-observations/action-1-architect-0-g1.json"
    )
    assert json.loads(observation_path.read_text(encoding="utf-8"))["wait_attempt"] == 1

    completed_body = '{"worker_id":"architect-0","status":"completed"}'
    post_output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "tool_name": "wait",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
        "tool_response": {
            "agents_states": {
                "agent-1": {"status": "completed", "message": completed_body},
            },
        },
    })), post_output) == 0

    assert native_path.read_text(encoding="utf-8") == completed_body
    observation = json.loads(observation_path.read_text(encoding="utf-8"))
    assert observation["native_status"] == "completed"
    assert observation["wait_attempt"] == 1


def test_codex_post_tool_persists_real_wait_message_body_byte_for_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 Codex wait 将完成 envelope 放在 target.message 中。"""

    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "critic-0",
        "execution_generation": 1,
        "fencing_token": "b" * 64,
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
        "native_result_path": _native_result_ref("action-1", "critic-0"),
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    path = tmp_path / str(worker["native_result_path"])
    _record_spawn(codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1")
    _pre_wait(codex_hooks, tmp_path, ["agent-1"])
    completed = (
        '{"worker_id":"critic-0","status":"completed",'
        '"payload":{"verdict":"APPROVE"}}'
    )
    wait_raw = json.dumps({
        "agents_states": {
            "agent-1": {"status": "completed", "message": completed},
        },
    })
    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["agent-1"]}, "tool_response": wait_raw,
    })), output) == 0
    assert path.read_bytes() == completed.encode()
    assert "完成证据已固化" in json.loads(output.getvalue())["systemMessage"]


def test_codex_post_tool_records_completed_status_without_null_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 Codex completed:null 只能形成终态观察，不能伪造业务正文。"""

    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": "a" * 64,
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
        "native_result_path": ".ae-state/host-runtime/native-results/developer.json",
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text(
        '{"receiver_thread_ids":["agent-1"]}', encoding="utf-8"
    )
    output = StringIO()
    wait_raw = json.dumps({
        "agents_states": {
            "agent-1": {"status": "completed", "message": None},
        },
    })
    _pre_wait(codex_hooks, tmp_path, ["agent-1"])

    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
        "tool_response": wait_raw,
    })), output) == 0

    observation = json.loads(
        (tmp_path / ".ae-state/host-runtime/worker-observations/"
         "action-1-developer-0-g1.json").read_text(encoding="utf-8")
    )
    assert observation["native_status"] == "completed"
    assert observation["native_worker_handle"] == "agent-1"
    assert "--native-status-only" in json.loads(
        output.getvalue()
    )["systemMessage"]
    assert native_path.read_text(encoding="utf-8") == (
        '{"receiver_thread_ids":["agent-1"]}'
    )


def test_codex_wait_post_tool_records_running_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """wait 未终态时，Hook 必须自动落盘 Action-scoped 观察事实。"""

    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": "a" * 64,
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
        "native_result_path": ".ae-state/host-runtime/native-results/developer.json",
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text(
        '{"receiver_thread_ids":["agent-1"]}', encoding="utf-8"
    )
    output = StringIO()
    wait_raw = json.dumps({
        "agents_states": {
            "agent-1": {"status": "running", "message": "仍在运行"},
        },
    })
    _pre_wait(codex_hooks, tmp_path, ["agent-1"])

    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
        "tool_response": wait_raw,
    })), output) == 0

    observation = json.loads(
        (tmp_path / ".ae-state/host-runtime/worker-observations/"
         "action-1-developer-0-g1.json").read_text(encoding="utf-8")
    )
    assert observation["native_status"] == "running"
    assert observation["wait_attempt"] == 1
    assert observation["owner_known"] is True


def test_codex_wait_errored_is_terminal_without_business_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """宿主用量错误是原生终态，错误消息不能变成业务结果。"""

    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "architect-0",
        "execution_generation": 1,
        "fencing_token": "a" * 64,
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
        "native_result_path": ".ae-state/host-runtime/native-results/architect.json",
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    native_path = tmp_path / str(worker["native_result_path"])
    _record_spawn(codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1")
    _pre_wait(codex_hooks, tmp_path, ["agent-1"])

    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "tool_name": "multi_agent_v1wait_agent",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
        "tool_response": json.dumps({
            "agents_states": {
                "agent-1": {"status": "errored", "message": "usage limit"},
            },
            "timed_out": False,
        }),
    })), output) == 0

    observation = json.loads((
        tmp_path / ".ae-state/host-runtime/worker-observations/"
        "action-1-architect-0-g1.json"
    ).read_text(encoding="utf-8"))
    assert observation["native_status"] == "failed"
    assert observation["owner_known"] is True
    assert not native_path.exists()
    assert "--native-status-only" in json.loads(output.getvalue())["systemMessage"]


def test_codex_pre_wait_reserves_per_worker_attempt_and_post_wait_records_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """多目标 wait 必须先预留预算，再逐 Worker 固化混合终态。"""

    from auto_engineering.host import codex_hooks

    workers = [
        {
            "worker_id": f"developer-{index}",
            "execution_generation": 1,
            "fencing_token": str(index + 1) * 64,
            "native_result_path": _native_result_ref("action-batch", f"developer-{index}"),
            "worker_observation": {
                "mode": "native_wait",
                "wait_timeout_ms": 300_000,
            },
        }
        for index in range(2)
    ]
    agent_ids = ["agent-one", "agent-two"]
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: workers,
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: SimpleNamespace(
            action_message_id="action-batch", disposition="CONTINUE",
            execution_generation=1, fencing_token="b" * 64,
        ),
    )
    for worker, agent_id in zip(workers, agent_ids, strict=True):
        _record_spawn(
            codex_hooks, tmp_path, worker,
            action_id="action-batch", handle=agent_id,
        )

    pre_output = StringIO()
    pre_payload = {
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": agent_ids, "timeout_ms": 300_000},
    }
    assert codex_hooks.main(StringIO(json.dumps(pre_payload)), pre_output) == 0
    from auto_engineering.host.worker_observation import observation_relative_path

    observation_paths = [
        tmp_path / observation_relative_path("action-batch", worker["worker_id"], 1)
        for worker in workers
    ]
    intents = [json.loads(path.read_text(encoding="utf-8")) for path in observation_paths]
    assert [item["native_status"] for item in intents] == ["wait_pending"] * 2
    assert [item["wait_attempt"] for item in intents] == [1, 1]

    completed_body = '{"worker_id":"developer-1","status":"completed","payload":{"ok":true}}'
    post_output = StringIO()
    post_payload = {
        **pre_payload,
        "hook_event_name": "PostToolUse",
        "tool_response": json.dumps({
            "agents_states": {
                "agent-one": {"status": "running", "message": "仍在运行"},
                "agent-two": {"status": "completed", "message": completed_body},
            },
        }),
    }
    assert codex_hooks.main(StringIO(json.dumps(post_payload)), post_output) == 0

    observations = [
        json.loads(path.read_text(encoding="utf-8")) for path in observation_paths
    ]
    assert [item["native_status"] for item in observations] == ["running", "completed"]
    assert [item["wait_attempt"] for item in observations] == [1, 1]
    assert (tmp_path / str(workers[1]["native_result_path"])).read_text(
        encoding="utf-8"
    ) == completed_body
    assert "agent-one" in json.loads(post_output.getvalue())["systemMessage"]


def test_codex_pre_wait_denies_when_wait_intent_cannot_be_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": "a" * 64,
        "native_result_path": _native_result_ref("action-1", "developer-0"),
        "worker_observation": {
            "mode": "native_wait",
            "wait_timeout_ms": 300_000,
        },
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    _record_spawn(codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1")

    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    monkeypatch.setattr(
        WorkerObservationStore,
        "save",
        lambda *_: (_ for _ in ()).throw(OSError("disk full")),
    )
    output = StringIO()
    payload = {
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
    }

    assert codex_hooks.main(StringIO(json.dumps(payload)), output) == 0

    response = json.loads(output.getvalue())
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "wait 预算未能固化" in response["systemMessage"]


def test_codex_pre_wait_denies_ambiguous_persisted_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.worker_observation import observation_relative_path

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": "a" * 64,
        "native_result_path": _native_result_ref("action-1", "developer-0"),
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    _record_spawn(codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1")
    observation_path = tmp_path / observation_relative_path(
        "action-1", "developer-0", 1
    )
    observation_bytes = observation_path.read_bytes()
    ambiguous_observation = observation_bytes.replace(
        b'"native_status":"running"',
        b'"native_status":"failed","native_status":"running"',
    )
    assert ambiguous_observation != observation_bytes
    observation_path.write_bytes(ambiguous_observation)

    output = StringIO()
    payload = {
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
    }
    assert codex_hooks.main(StringIO(json.dumps(payload)), output) == 0

    response = json.loads(output.getvalue())
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "已阻止 Codex Worker wait" in response["systemMessage"]


def test_codex_pre_wait_denies_retry_when_prior_intent_is_still_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PostToolUse 中断或落盘失败后，未决 intent 不得被重置为新预算。"""

    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "developer-0", "execution_generation": 1,
        "fencing_token": "a" * 64,
        "native_result_path": _native_result_ref("action-1", "developer-0"),
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    _record_spawn(codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1")
    _pre_wait(codex_hooks, tmp_path, ["agent-1"])

    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse", "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
    })), output) == 0
    response = json.loads(output.getvalue())
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "未固化" in response["systemMessage"]


def test_codex_post_wait_preserves_native_completion_before_observation_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.worker_observation import observation_relative_path
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    worker = {
        "worker_id": "developer-0", "execution_generation": 1,
        "fencing_token": "a" * 64,
        "native_result_path": _native_result_ref("action-1", "developer-0"),
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
    }
    native_path = tmp_path / str(worker["native_result_path"])
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    _record_spawn(codex_hooks, tmp_path, worker, action_id="action-1", handle="agent-1")
    _pre_wait(codex_hooks, tmp_path, ["agent-1"])
    completed = '{"worker_id":"developer-0","status":"completed"}'
    monkeypatch.setattr(
        WorkerObservationStore,
        "save",
        lambda *_: (_ for _ in ()).throw(OSError("disk full")),
    )
    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent", "tool_input": {"targets": ["agent-1"]},
        "tool_response": json.dumps({
            "agents_states": {"agent-1": {"status": "completed", "message": completed}},
        }),
    })), output) == 0

    assert native_path.read_text(encoding="utf-8") == completed
    observation = json.loads((tmp_path / observation_relative_path(
        "action-1", "developer-0", 1,
    )).read_text(encoding="utf-8"))
    assert observation["native_status"] == "wait_pending"
    assert "观察未能固化" in json.loads(output.getvalue())["systemMessage"]


def test_codex_pre_wait_denies_after_three_persisted_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    worker = {
        "worker_id": "developer-0", "execution_generation": 1,
        "fencing_token": "a" * 64,
        "native_result_path": ".ae-state/host-runtime/native-results/developer.json",
        "worker_observation": {
            "mode": "native_wait", "wait_timeout_ms": 300_000, "max_waits": 3,
        },
    }
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text('{"receiver_thread_ids":["agent-1"]}', encoding="utf-8")
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    WorkerObservationStore(tmp_path).save(WorkerObservationRecord(
        schema_version="1.1", action_message_id="action-1",
        worker_id="developer-0", execution_generation=1,
        fencing_token="a" * 64, observed_at="2026-10-03T00:00:00+00:00",
        native_status="running", wait_attempt=3, owner_known=True,
        native_worker_handle="agent-1",
        host_fencing_token="a" * 64,
    ))

    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse", "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
    })), output) == 0
    response = json.loads(output.getvalue())
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "预算已耗尽" in response["systemMessage"]


@pytest.mark.parametrize("targets", [["unbound-agent"], ["agent-1", "agent-1"]])
def test_codex_pre_wait_denies_unbound_or_duplicate_targets(
    targets: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "developer-0", "execution_generation": 1,
        "fencing_token": "a" * 64,
        "native_result_path": ".ae-state/host-runtime/native-results/developer.json",
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
    }
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text('{"receiver_thread_ids":["agent-1"]}', encoding="utf-8")
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )

    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse", "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": targets, "timeout_ms": 300_000},
    })), output) == 0
    response = json.loads(output.getvalue())
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_codex_wait_third_observation_requires_owner_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """三次长等待后不得把 CONTINUE 静默交还给宿主。"""

    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "developer-0",
        "execution_generation": 1,
        "fencing_token": "a" * 64,
        "worker_observation": {"mode": "native_wait", "wait_timeout_ms": 300_000},
        "native_result_path": ".ae-state/host-runtime/native-results/developer.json",
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _store: _active_lease(),
    )
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text(
        '{"receiver_thread_ids":["agent-1"]}', encoding="utf-8"
    )
    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    WorkerObservationStore(tmp_path).save(WorkerObservationRecord(
        schema_version="1.1", action_message_id="action-1",
        worker_id="developer-0", execution_generation=1,
        fencing_token="a" * 64, observed_at="2026-10-03T00:00:00+00:00",
        native_status="running", wait_attempt=2, owner_known=True,
        native_worker_handle="agent-1",
        host_fencing_token="a" * 64,
    ))
    observation_path = (
        tmp_path / ".ae-state/host-runtime/worker-observations/"
        "action-1-developer-0-g1.json"
    )
    _pre_wait(codex_hooks, tmp_path, ["agent-1"])
    output = StringIO()
    wait_raw = json.dumps({
        "agents_states": {
            "agent-1": {"status": "running", "message": "仍在运行"},
        },
    })

    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["agent-1"], "timeout_ms": 300_000},
        "tool_response": wait_raw,
    })), output) == 0

    response = json.loads(output.getvalue())
    assert "所有权不确定" in response["systemMessage"]
    observation = json.loads(observation_path.read_text(encoding="utf-8"))
    assert observation["native_status"] == "unknown"
    assert observation["wait_attempt"] == 3
    assert observation["owner_known"] is False


def test_codex_post_tool_preserves_structured_response_from_wire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks

    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [{
            "worker_id": "developer-0",
            "native_launch_prompt": "native-prompt",
            "native_result_path": ".ae-state/host-runtime/native-results/developer.json",
        }],
    )
    output = StringIO()
    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "tool_name": "collaboration.spawn_agent",
        "tool_input": {"prompt": "native-prompt"},
        "tool_response": {"receiver_thread_ids": ["agent-1"]},
    })), output) == 0
    assert "spawn 无法绑定 Worker" in json.loads(output.getvalue())["systemMessage"]


def test_codex_hook_extracts_exact_json_object_bytes() -> None:
    from auto_engineering.host.codex_native_result import raw_hook_response

    wire = '{"tool_name":"spawn_agent","tool_response": { "receiver_thread_ids" : ["agent-1"] }}'

    assert raw_hook_response(wire) == b'{ "receiver_thread_ids" : ["agent-1"] }'
    assert raw_hook_response(
        '{"tool_response":{"agent_id":"first"},"tool_response":{"agent_id":"second"}}'
    ) is None


def test_codex_pre_tool_blocks_native_contract_guard_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from auto_engineering.host import codex_hooks
    from auto_engineering.host.native_launch_guard import NativeLaunchGuardError

    def reject(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise NativeLaunchGuardError("NATIVE_LAUNCH_PROMPT_MISMATCH")

    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.guard_active_native_tool_call",
        reject,
    )
    output = StringIO()
    payload = {
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "collaboration.spawn_agent",
        "tool_input": {"prompt": "stale"},
    }

    assert codex_hooks.main(StringIO(json.dumps(payload)), output) == 0
    response = json.loads(output.getvalue())
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert response["hookSpecificOutput"]["permissionDecisionReason"] == response[
        "systemMessage"
    ]
    assert "原生 Worker 启动" in response["systemMessage"]


def test_codex_pre_tool_blocks_changed_flat_spawn_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import codex_hooks

    worker = {
        "worker_id": "architect-0",
        "native_launch_prompt": "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\n"
        "VERBATIM=1;NO_EXTRA\n"
        '{"outcome_path":"expected.json","prompt_sha256":"abc"}',
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    output = StringIO()

    assert codex_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PreToolUse", "cwd": str(tmp_path),
        "tool_name": "spawn_agent",
        "tool_input": {
            "message": str(worker["native_launch_prompt"]).replace(
                "expected.json", "changed.json",
            ),
            "fork_context": False,
        },
    })), output) == 0

    response = json.loads(output.getvalue())
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "原生 Worker 启动" in response["systemMessage"]


def test_codex_pre_tool_blocks_wait_timeout_that_ignores_action_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hook 层必须阻止宿主绕过 Action 注入的等待预算。"""

    from auto_engineering.host import codex_hooks

    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [{
            "worker_id": "architect-0",
            "worker_observation": {
                "mode": "native_wait",
                "wait_timeout_ms": 300_000,
            },
        }],
    )
    output = StringIO()
    payload = {
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "collaboration.wait_agent",
        "tool_input": {"targets": ["architect-native"], "timeout_ms": 30_000},
    }

    assert codex_hooks.main(StringIO(json.dumps(payload)), output) == 0
    response = json.loads(output.getvalue())
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "短等待" in response["systemMessage"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"hook_event_name": "Unknown", "cwd": "/tmp"},
        {"hook_event_name": "Stop"},
    ],
)
def test_normalizer_rejects_incomplete_or_unknown_events(
    payload: dict[str, object],
) -> None:
    from auto_engineering.host.codex_hooks import normalize_codex_event

    with pytest.raises(ValueError):
        normalize_codex_event(payload)


@pytest.mark.parametrize("payload", ["[]", "{not-json"])
def test_hook_main_safely_reports_invalid_stdin(payload: str) -> None:
    from auto_engineering.host.codex_hooks import main

    output = StringIO()

    assert main(StringIO(payload), output) == 0
    response = json.loads(output.getvalue())
    assert "安全跳过" in response["systemMessage"]


def test_malformed_pre_tool_hook_blocks_pending_tool_call() -> None:
    from auto_engineering.host.codex_hook_dispatch import main

    output = StringIO()
    errors = StringIO()

    result = main(
        StringIO(json.dumps({"hook_event_name": "PreToolUse"})),
        output,
        stderr=errors,
    )

    assert result == 2
    assert output.getvalue() == ""
    assert "拒绝执行" in errors.getvalue()


def test_configured_pre_tool_hook_blocks_invalid_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host.codex_hook_dispatch import main

    monkeypatch.setenv("AE_CODEX_HOOK_EVENT", "PreToolUse")
    output = StringIO()
    errors = StringIO()

    result = main(StringIO("{not-json"), output, stderr=errors)

    assert result == 2
    assert output.getvalue() == ""
    assert "拒绝执行" in errors.getvalue()


def test_configured_pre_tool_hook_rejects_a_different_wire_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host.codex_hook_dispatch import main

    monkeypatch.setenv("AE_CODEX_HOOK_EVENT", "PreToolUse")
    output = StringIO()
    errors = StringIO()

    result = main(
        StringIO(json.dumps({
            "hook_event_name": "SessionStart",
            "cwd": str(tmp_path),
            "session_id": "session-1",
        })),
        output,
        stderr=errors,
    )

    assert result == 2
    assert output.getvalue() == ""
    assert "事件类型不匹配" in errors.getvalue()


def test_codex_hook_handler_reads_valid_json_from_stdin(tmp_path: Path) -> None:
    handler = ROOT / "hooks" / "codex-hook.sh"
    environ = {"PLUGIN_ROOT": str(ROOT), "PATH": "/usr/bin:/bin"}
    payload = json.dumps({
        "hook_event_name": "SessionStart",
        "cwd": str(tmp_path),
        "session_id": "session-1",
    })

    result = subprocess.run(
        [str(handler), "SessionStart"],
        input=payload,
        env=environ,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert result.stderr == ""
    assert result.stdout == ""
    assert not (tmp_path / ".ae-state").exists()


def test_codex_hook_handler_safely_skips_invalid_json() -> None:
    handler = ROOT / "hooks" / "codex-hook.sh"
    environ = {"PLUGIN_ROOT": str(ROOT), "PATH": "/usr/bin:/bin"}

    result = subprocess.run(
        [str(handler), "SessionStart"],
        input="{not-json",
        env=environ,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert result.stdout == result.stderr == ""


def test_codex_hook_runs_from_windows_scripts_runtime_under_msys(
    tmp_path: Path,
) -> None:
    import shlex
    import sys

    from tests.subprocess_env import build_test_subprocess_env

    project = tmp_path / "project"
    runtime_python = (
        project / ".ae-state/.ae-runtime/Scripts/python.exe"
    )
    runtime_python.parent.mkdir(parents=True)
    runtime_python.write_text(
        "#!/bin/sh\n"
        f"exec {shlex.quote(sys.executable)} \"$@\"\n",
        encoding="utf-8",
    )
    runtime_python.chmod(0o755)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    uname = fake_bin / "uname"
    uname.write_text("#!/bin/sh\nprintf '%s\\n' MSYS_NT-10.0\n", encoding="utf-8")
    uname.chmod(0o755)
    session_run_id = "a" * 32
    environment = build_test_subprocess_env({
        "PLUGIN_ROOT": str(ROOT),
        "PYTHONPATH": str(ROOT),
        "AE_HOST_ADAPTER_ACTIVE": "1",
        "AE_HOST_ADAPTER_SESSION_RUN_ID": session_run_id,
    })
    environment["PATH"] = f"{fake_bin}:{environment.get('PATH', '/usr/bin:/bin')}"
    payload = json.dumps({
        "hook_event_name": "SessionStart",
        "cwd": str(project),
        "session_id": "session-windows-test",
    })

    result = subprocess.run(
        [str(ROOT / "hooks/codex-hook.sh"), "SessionStart"],
        input=payload,
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["systemMessage"] == (
        "Auto-Engineering 已绑定本次 Codex 会话身份"
    )


@pytest.mark.parametrize("case", ["missing", "first", "observed", "stale", "symlink", "adapter"])
def test_repeated_desktop_stop_preserves_unattested_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    from auto_engineering.host import native_launch_runtime
    from auto_engineering.host.codex_hooks import main
    from auto_engineering.host.path_contract import worker_outcome_path
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    monkeypatch.delenv("AE_HOST_ADAPTER_ACTIVE", raising=False)
    if case == "adapter":
        monkeypatch.setenv("AE_HOST_ADAPTER_ACTIVE", "1")
    store = HostRunLeaseStore(tmp_path)
    store.save(HostRunLease("1.0", "thread", "action", "codex", "session", "build", "CONTINUE", True, False))
    lease = store.load()
    path = worker_outcome_path("action", "architect-0", 2 if case == "stale" else 1)
    outcome = tmp_path / path
    outcome.parent.mkdir(parents=True)
    if case == "symlink":
        outcome.symlink_to(store.path)
    else:
        outcome.write_text("{}")
    worker = {"worker_id": "architect-0", "outcome_path": path,
              "native_worker_handle": "existing" if case == "observed" else None}
    monkeypatch.setattr(native_launch_runtime, "active_native_workers", lambda **kwargs: [worker])
    output = StringIO()
    assert main(StringIO(json.dumps({
        "hook_event_name": "Stop", "cwd": str(tmp_path), "session_id": "session",
        "stop_hook_active": case != "first",
    })), output) == 0
    response = json.loads(output.getvalue())
    if case == "missing":
        assert "decision" not in response
        assert "未完成" in response["systemMessage"]
    else:
        assert response["decision"] == "block"
    assert store.load() == lease


def test_stop_hook_blocks_same_session_with_continue_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import HostPlatform
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        host_session_id_from_environ,
    )

    monkeypatch.setenv("CODEX_THREAD_ID", "thread-1")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-1")

    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="codex",
        host_session_id=host_session_id_from_environ(
            HostPlatform.CODEX,
            {
                "CODEX_THREAD_ID": "thread-1",
                "CODEX_SESSION_ID": "session-1",
            },
        ) or "",
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
    ))
    output = StringIO()
    payload = {
        "hook_event_name": "Stop",
        "cwd": str(tmp_path),
        "session_id": "session-1",
    }

    from auto_engineering.host.codex_hooks import main

    assert main(StringIO(json.dumps(payload)), output) == 0
    response = json.loads(output.getvalue())
    assert response == {
        "decision": "block",
        "reason": "Auto-Engineering 仍有必须继续执行的 Action；请按当前 Action 继续，不要重新启动已完成的 Worker。",
        "systemMessage": "Auto-Engineering 仍有必须继续执行的 Action",
    }


def test_stop_hook_allows_bound_protocol_failure_to_stop_once(
    tmp_path: Path,
) -> None:
    """宿主交接协议已经正式失败时，不能用旧 CONTINUE 租约制造重复循环。"""

    from auto_engineering.host.codex_hooks import main
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    lease = HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="codex", host_session_id="session-1", build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
    )
    HostRunLeaseStore(tmp_path).save(lease)
    stored_lease = HostRunLeaseStore(tmp_path).load()
    journal_path = tmp_path / ".ae-state/host-runtime/outcomes/action-1.json"
    journal_path.parent.mkdir(parents=True)
    journal_path.write_text(json.dumps({
        "schema_version": "1.0", "status": "protocol_failed",
        "failure_kind": "protocol", "action_message_id": "action-1",
        "core_error_code": "HOST_PROTOCOL_RETRY_EXHAUSTED",
        "result": {
            "message_type": "result", "thread_id": "thread-1",
            "causation_id": "action-1", "spawned": False,
            "spawn_error_code": "HOST_PROTOCOL_FAILURE",
        },
    }), encoding="utf-8")

    output = StringIO()
    assert main(StringIO(json.dumps({
        "hook_event_name": "Stop", "cwd": str(tmp_path),
        "session_id": "session-1",
    })), output) == 0
    response = json.loads(output.getvalue())
    assert "decision" not in response
    assert "协议" in response["systemMessage"]
    assert HostRunLeaseStore(tmp_path).load() == stored_lease


@pytest.mark.parametrize(
    "change", ["thread_id", "causation_id", "status", "core_error_code"],
)
def test_stop_hook_keeps_blocking_unbound_protocol_failure(
    tmp_path: Path, change: str,
) -> None:
    from auto_engineering.host.codex_hooks import main
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="codex", host_session_id="session-1", build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
    ))
    result = {
        "message_type": "result", "thread_id": "thread-1",
        "causation_id": "action-1", "spawned": False,
        "spawn_error_code": "HOST_PROTOCOL_FAILURE",
    }
    journal = {
        "schema_version": "1.0", "status": "protocol_failed",
        "failure_kind": "protocol", "action_message_id": "action-1",
        "core_error_code": "HOST_PROTOCOL_RETRY_EXHAUSTED",
        "result": result,
    }
    if change == "status":
        journal["status"] = "prepared"
    elif change == "core_error_code":
        journal.pop("core_error_code")
    else:
        result[change] = "other"
    journal_path = tmp_path / ".ae-state/host-runtime/outcomes/action-1.json"
    journal_path.parent.mkdir(parents=True)
    journal_path.write_text(json.dumps(journal), encoding="utf-8")
    output = StringIO()
    assert main(StringIO(json.dumps({
        "hook_event_name": "Stop", "cwd": str(tmp_path),
        "session_id": "session-1",
    })), output) == 0
    assert json.loads(output.getvalue())["decision"] == "block"


def test_stop_hook_warns_and_yields_when_lease_is_corrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lease_path = tmp_path / ".ae-state/host-runtime/active-lease.json"
    lease_path.parent.mkdir(parents=True)
    lease_path.write_text("{invalid", encoding="utf-8")
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-1")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-1")
    output = StringIO()
    payload = {
        "hook_event_name": "Stop",
        "cwd": str(tmp_path),
        "session_id": "session-1",
        "stop_hook_active": False,
    }

    from auto_engineering.host.codex_hooks import main

    assert main(StringIO(json.dumps(payload)), output) == 0
    response = json.loads(output.getvalue())
    assert response == {
        "systemMessage": (
            "Auto-Engineering 运行租约损坏，无法确认是否仍有未完成任务；"
            "已停止自动续跑，请检查项目状态。"
        ),
    }


def test_claude_stop_hook_blocks_same_session_with_continue_lease(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="claude-code",
        host_session_id="session-1",
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
    ))
    output = StringIO()
    payload = {
        "hook_event_name": "Stop",
        "cwd": str(tmp_path),
        "session_id": "session-1",
    }

    from auto_engineering.host.claude_hooks import main

    assert main(StringIO(json.dumps(payload)), output) == 0
    response = json.loads(output.getvalue())
    assert response["decision"] == "block"
    assert response["reason_code"] == "AE_CONTINUATION_REQUIRED"
    assert response["continuation"]["resume_operation"]["argv"] == [
        "dev-loop", "--resume", "thread-1",
    ]


def test_claude_stop_shell_uses_plugin_runtime(tmp_path: Path) -> None:
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="claude-code",
        host_session_id="session-1",
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
    ))
    payload = json.dumps({
        "hook_event_name": "Stop",
        "cwd": str(tmp_path),
        "session_id": "session-1",
    })

    result = subprocess.run(
        [str(ROOT / "hooks" / "stop.sh")],
        input=payload,
        env={"PLUGIN_ROOT": str(ROOT), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert json.loads(result.stdout)["decision"] == "block"


def test_claude_stop_shell_uses_only_dedicated_runtime_contract() -> None:
    source = (ROOT / "hooks" / "stop.sh").read_text(encoding="utf-8")

    assert '"$PLUGIN_DIR/scripts/ae-run" --print-runtime-python' in source
    assert 'exec "$RUNTIME_PYTHON" -m auto_engineering.host.claude_hooks' in source
    assert '"$PLUGIN_DIR/.venv/bin/python"' not in source
    assert '"$PLUGIN_DIR/scripts/ae-run" --run-module' in source
