"""canonical watchdog 的直接行为测试。"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import auto_engineering.host.process_control as process_control
import auto_engineering.host.protocol_refusals as protocol_refusals
import auto_engineering.host.watchdog as watchdog
from auto_engineering.host.action_mapper_contracts import worker_fencing_token


def test_alive_distinguishes_running_zombie_and_missing_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(process_control.os, "kill", lambda *_: None)
    monkeypatch.setattr(
        process_control.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout="R\n"),
    )
    assert process_control._alive(10) is True
    monkeypatch.setattr(
        process_control.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout="Z\n"),
    )
    assert process_control._alive(10) is False
    monkeypatch.setattr(
        process_control.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("ps unavailable")),
    )
    assert process_control._alive(10) is True
    monkeypatch.setattr(process_control.os, "kill", lambda *_: None)
    monkeypatch.setattr(
        process_control.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=""),
    )
    assert process_control._alive(10) is False
    monkeypatch.setattr(
        process_control.os,
        "kill",
        lambda *_: (_ for _ in ()).throw(PermissionError),
    )
    assert process_control._alive(10) is True
    monkeypatch.setattr(
        process_control.os,
        "kill",
        lambda *_: (_ for _ in ()).throw(ProcessLookupError),
    )
    assert process_control._alive(10) is False


def test_alive_uses_native_windows_check_without_os_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(process_control.sys, "platform", "win32")
    monkeypatch.setattr(
        process_control.os,
        "kill",
        lambda *_: (_ for _ in ()).throw(AssertionError("os.kill must not run on Windows")),
    )
    monkeypatch.setattr(process_control, "process_is_running", lambda _pid: True)

    assert process_control._alive(10) is True
    monkeypatch.setattr(process_control, "process_is_running", lambda _pid: None)
    assert process_control._alive(10) is True


def test_expected_process_alive_rejects_reused_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        process_control,
        "process_start_identity",
        lambda pid: "linux:10:200" if pid == 10 else None,
    )
    monkeypatch.setattr(process_control, "_alive", lambda _pid: True)

    assert watchdog._expected_process_alive(10, "linux:10:100") is False
    assert watchdog._expected_process_alive(10, "linux:10:200") is True
    assert watchdog._expected_process_alive(10, "") is False


def test_process_control_cli_requires_and_forwards_bound_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        process_control,
        "_request_stop",
        lambda control_socket, *, expected_identity, marker: calls.append(
            (control_socket, expected_identity, marker)
        ) or True,
    )

    result = process_control.main([
        "terminate", "--control-socket", str(tmp_path / "control.sock"),
        "--expected-identity", "darwin:42:100:20",
        "--marker", str(tmp_path / "interrupt.marker"),
    ])

    assert result == 0
    assert calls == [
        (tmp_path / "control.sock", "darwin:42:100:20", tmp_path / "interrupt.marker")
    ]


def test_process_control_cli_refuses_to_signal_when_identity_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(process_control, "_request_stop", lambda *_args, **_kwargs: False)

    result = process_control.main([
        "terminate", "--control-socket", str(tmp_path / "control.sock"),
        "--expected-identity", "darwin:42:100:20",
        "--marker", str(tmp_path / "interrupt.marker"),
    ])

    assert result == 75


def test_terminate_does_not_signal_pid_when_identity_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[object] = []
    monkeypatch.setattr(watchdog, "_expected_process_alive", lambda *_: False)
    monkeypatch.setattr(watchdog, "_request_stop", lambda *args, **kwargs: requests.append((args, kwargs)))

    assert watchdog._terminate(
        42,
        tmp_path / "idle.marker",
        expected_identity="linux:42:100",
        control_socket=tmp_path / "control.sock",
    ) is True
    assert requests == []


def test_terminate_does_not_signal_when_identity_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[object] = []
    monkeypatch.setattr(watchdog, "_expected_process_alive", lambda *_: False)
    monkeypatch.setattr(watchdog, "_request_stop", lambda *args, **kwargs: requests.append((args, kwargs)))

    completed = watchdog._terminate(
        42,
        tmp_path / "idle.marker",
        expected_identity="darwin:42:100:20",
        control_socket=tmp_path / "control.sock",
    )

    assert completed is True
    assert requests == []


def test_terminate_requests_stop_only_through_parent_control_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Path, str, Path]] = []
    monkeypatch.setattr(watchdog, "_expected_process_alive", lambda *_: True)
    monkeypatch.setattr(
        watchdog,
        "_request_stop",
        lambda path, *, expected_identity, marker: calls.append(
            (path, expected_identity, marker)
        ) or True,
    )
    marker = tmp_path / "idle.marker"
    control_socket = tmp_path / "control.sock"
    assert watchdog._terminate(
        42,
        marker,
        expected_identity="darwin:42:100:20",
        control_socket=control_socket,
    ) is True
    assert calls == [(control_socket, "darwin:42:100:20", marker)]
    assert not marker.exists()


def test_event_store_signature_uses_canonical_reader_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeStore:
        def __init__(self, path: Path, *, read_only: bool) -> None:
            assert path == tmp_path / "events.db"
            assert read_only is True

        def __enter__(self) -> FakeStore:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def semantic_signature(self, thread_id: str | None = None) -> tuple[str, ...]:
            assert thread_id is None
            return ("committed",)

    monkeypatch.setattr(watchdog, "SQLiteEventStore", FakeStore)
    assert watchdog._event_store_semantic_signature(tmp_path / "events.db") == (
        "committed",
    )

    class BrokenStore(FakeStore):
        def __enter__(self) -> BrokenStore:
            raise RuntimeError("broken store")

    monkeypatch.setattr(watchdog, "SQLiteEventStore", BrokenStore)
    assert watchdog._event_store_semantic_signature(tmp_path / "events.db") is None

    class EmptyStore(FakeStore):
        def semantic_signature(self, thread_id: str | None = None) -> None:
            assert thread_id is None
            return None

    monkeypatch.setattr(watchdog, "SQLiteEventStore", EmptyStore)
    assert watchdog._event_store_semantic_signature(tmp_path / "events.db") is None


def test_state_signature_normalizes_content_and_reads_event_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / ".ae-state"
    (state / "spawn-receipts").mkdir(parents=True)
    (state / "spawn-proofs").mkdir(parents=True)
    (state / "spawn-challenges").mkdir(parents=True)
    (state / "host-runtime" / "worker-outcomes").mkdir(parents=True)
    (state / "host-runtime" / "outcomes").mkdir(parents=True)
    (state / "events.db").write_bytes(b"database")
    (state / "spawn-receipts" / "receipt.json").write_text("receipt", encoding="utf-8")
    (state / "spawn-proofs" / "historical.json").write_text("proof", encoding="utf-8")
    (state / "spawn-challenges" / "historical.json").write_text("challenge", encoding="utf-8")
    (state / "host-runtime" / "worker-outcomes" / "one.json").write_text(
        '{"b":2,"a":1}', encoding="utf-8"
    )
    (state / "host-runtime" / "outcomes" / "bad.json").write_text(
        "not-json", encoding="utf-8"
    )
    monkeypatch.setattr(
        watchdog,
        "_event_store_semantic_signature",
        lambda path, *, thread_id: ("event", str(path), thread_id),
    )

    signature = watchdog._state_signature(state)

    assert any(item[0].endswith("events.db") for item in signature)
    assert any(item[0].endswith("one.json") for item in signature)
    assert any(item[0].endswith("bad.json") for item in signature)
    assert not any("spawn-receipts" in item[0] for item in signature)
    assert not any("spawn-proofs" in item[0] for item in signature)
    assert not any("spawn-challenges" in item[0] for item in signature)
    assert watchdog._content_marker(tmp_path / "missing.json") is None


def test_state_signature_skips_unreadable_and_unreadable_event_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / ".ae-state"
    state.mkdir()
    (state / "events.db").write_bytes(b"db")
    monkeypatch.setattr(
        watchdog,
        "_event_store_semantic_signature",
        lambda _, *, thread_id: None,
    )
    original_stat = Path.stat

    def stat_with_race(path: Path, *args: object, **kwargs: object):
        if path.name == "events.db":
            raise OSError("vanished")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_with_race)
    assert watchdog._state_signature(state) == ()


def test_state_signature_skips_unreadable_content_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / ".ae-state"
    outcomes = state / "host-runtime" / "outcomes"
    outcomes.mkdir(parents=True)
    (outcomes / "outcome.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(watchdog, "_content_marker", lambda _: None)
    assert watchdog._state_signature(state) == ()


def test_state_signature_fails_closed_for_directory_race_and_empty_event_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / ".ae-state"
    outcomes = state / "host-runtime" / "outcomes"
    outcomes.mkdir(parents=True)
    (outcomes / "race.json").write_text("{}", encoding="utf-8")
    (state / "events.db").write_bytes(b"db")
    original_stat = Path.stat

    def stat_with_race(path: Path, *args: object, **kwargs: object):
        if path.name == "race.json":
            raise OSError("vanished")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_with_race)
    monkeypatch.setattr(
        watchdog,
        "_event_store_semantic_signature",
        lambda _, *, thread_id: None,
    )
    assert watchdog._state_signature(state) == ()


def _write_lease(root: Path, *, platform: str = "claude-code") -> dict[str, object]:
    lease = {
        "platform": platform,
        "disposition": "CONTINUE",
        "action_message_id": "action-watchdog",
        "execution_generation": 2,
        "fencing_token": "a" * 64,
    }
    path = root / "host-runtime" / "active-lease.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lease), encoding="utf-8")
    return lease


def test_codex_wait_requires_current_bound_pending_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_lease(tmp_path, platform="codex")
    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setattr(watchdog.time, "time", lambda: 1000.0)
    path = tmp_path / "host-runtime" / "worker-observations" / "pending.json"
    path.parent.mkdir()
    record = {
        "observed_at": "1970-01-01T00:16:39+00:00",
        "action_message_id": "action-watchdog", "worker_id": "developer-0",
        "execution_generation": 2, "host_fencing_token": "a" * 64,
        "fencing_token": worker_fencing_token("action-watchdog", "developer-0", 2),
        "native_status": "wait_pending", "owner_known": True,
        "native_worker_handle": "worker-1", "wait_attempt": 1,
    }

    def active() -> bool:
        return watchdog._native_sync_wait_active(
            state_root=tmp_path, attempt_started_epoch=500.0, max_idle=240.0,
        )

    assert not active()
    for change in (
        {"native_status": "running"}, {"owner_known": False}, {"wait_attempt": 0},
        {"native_worker_handle": ""}, {"host_fencing_token": "b" * 64},
        {"execution_generation": 1}, {"observed_at": "1970-01-01T00:10:00+00:00"},
    ):
        path.write_text(json.dumps({**record, **change}), encoding="utf-8")
        assert not active()
    path.write_text(json.dumps(record), encoding="utf-8")
    assert active()
    monkeypatch.setenv("AE_HOST_PLATFORM", "claude-code")
    assert not active()


def test_native_sync_wait_active_accepts_startup_grace_and_bound_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_lease(tmp_path)
    monkeypatch.setenv("AE_HOST_PLATFORM", "claude-code")
    monkeypatch.setattr(watchdog.time, "time", lambda: 1000.0)
    assert watchdog._native_sync_wait_active(
        state_root=tmp_path, attempt_started_epoch=999.0, max_idle=1.0
    ) is True

    monkeypatch.setattr(watchdog.time, "time", lambda: 1000.0)
    observation_root = tmp_path / "host-runtime" / "worker-observations"
    observation_root.mkdir(parents=True)
    (observation_root / "running.json").write_text(
        json.dumps({
            "observed_at": "1970-01-01T00:16:39.123456789+0000",
            "action_message_id": "action-watchdog",
            "worker_id": "developer-0",
            "execution_generation": 2,
            "fencing_token": worker_fencing_token(
                "action-watchdog", "developer-0", 2
            ),
            "host_fencing_token": "a" * 64,
            "native_status": "running",
        }),
        encoding="utf-8",
    )
    assert watchdog._native_sync_wait_active(
        state_root=tmp_path, attempt_started_epoch=0.0, max_idle=0.1
    ) is True


@pytest.mark.parametrize(
    "observation",
    [
        "not-json",
        '{"observed_at":"1970-01-01T00:00:00+00:00",'
        '"observed_at":"1970-01-01T00:16:39+00:00",'
        '"action_message_id":"action-watchdog","execution_generation":2,'
        '"fencing_token":"' + ("a" * 64) + '","native_status":"running"}',
        {},
        {"observed_at": "not-a-date"},
        {"observed_at": "1970-01-01T00:16:39+00:00", "native_status": "done"},
        {
            "observed_at": "1970-01-01T00:16:39+00:00",
            "action_message_id": "other-action",
            "execution_generation": 2,
            "fencing_token": "a" * 64,
            "native_status": "running",
        },
    ],
)
def test_native_sync_wait_active_rejects_stale_or_malformed_observation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    observation: object,
) -> None:
    _write_lease(tmp_path)
    monkeypatch.setenv("AE_HOST_PLATFORM", "claude-code")
    monkeypatch.setattr(watchdog.time, "time", lambda: 1000.0)
    root = tmp_path / "host-runtime" / "worker-observations"
    root.mkdir(parents=True)
    value = observation if isinstance(observation, str) else json.dumps(observation)
    (root / "observation.json").write_text(value, encoding="utf-8")
    assert watchdog._native_sync_wait_active(
        state_root=tmp_path, attempt_started_epoch=0.0, max_idle=1.0
    ) is False


def test_native_sync_wait_active_fails_closed_without_observation_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_lease(tmp_path)
    monkeypatch.setenv("AE_HOST_PLATFORM", "claude-code")
    monkeypatch.setattr(watchdog.time, "time", lambda: 1000.0)
    assert watchdog._native_sync_wait_active(
        state_root=tmp_path, attempt_started_epoch=0.0, max_idle=1.0
    ) is False


def test_native_sync_wait_active_fails_closed_when_lease_is_missing(
    tmp_path: Path,
) -> None:
    assert watchdog._native_sync_wait_active(
        state_root=tmp_path, attempt_started_epoch=0.0, max_idle=1.0
    ) is False


@pytest.mark.parametrize(
    "lease",
    [
        None,
        {"platform": "codex", "disposition": "CONTINUE"},
        {
            "platform": "claude-code",
            "disposition": "CONTINUE",
            "action_message_id": "action-watchdog",
            "execution_generation": 0,
            "fencing_token": "bad",
        },
    ],
)
def test_native_sync_wait_active_rejects_invalid_lease(
    tmp_path: Path, lease: object
) -> None:
    path = tmp_path / "host-runtime" / "active-lease.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lease), encoding="utf-8")
    assert watchdog._native_sync_wait_active(
        state_root=tmp_path, attempt_started_epoch=0.0, max_idle=1.0
    ) is False


def test_meaningful_stream_activity_whitelists_first_terminal_and_agent_message() -> None:
    assert watchdog._meaningful_stream_activity(
        ["", "noise", "[]", '{"type":"message"}'], terminal_seen=False
    ) == (False, False)
    assert watchdog._meaningful_stream_activity(
        ['{"type":"item.completed","item":{"type":"agent_message"}}'],
        terminal_seen=False,
    ) == (True, False)
    assert watchdog._meaningful_stream_activity(
        ['{"type":"result"}'], terminal_seen=False
    ) == (True, True)
    assert watchdog._meaningful_stream_activity(
        ['{"type":"result"}', '{"type":"message","is_api_error_message":true}'],
        terminal_seen=True,
    ) == (False, True)
    assert watchdog._meaningful_stream_activity(
        ['{"type":"message","is_api_error_message":true}'],
        terminal_seen=False,
    ) == (True, True)
    assert watchdog._meaningful_stream_activity(
        ['{"type":"item.completed","item":{"type":"tool_call"}}'],
        terminal_seen=False,
    ) == (False, False)


def test_meaningful_stream_activity_accepts_claude_text_not_internal_events() -> None:
    assistant_text = json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": "已检查配置并继续处理。"}]},
    }, ensure_ascii=False)
    thinking_only = json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": "thinking", "thinking": "分析中"}]},
    }, ensure_ascii=False)
    tool_call_only = json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": "tool_use", "name": "Read"}]},
    }, ensure_ascii=False)
    tool_receipt_only = json.dumps({
        "type": "user",
        "message": {"content": [{"type": "tool_result", "content": "读取完成"}]},
    }, ensure_ascii=False)

    assert watchdog._meaningful_stream_activity(
        [assistant_text], terminal_seen=False
    ) == (True, False)
    assert watchdog._meaningful_stream_activity(
        [thinking_only, tool_call_only, tool_receipt_only], terminal_seen=False
    ) == (False, False)


def test_meaningful_stream_activity_accepts_tool_events_from_bound_subagent() -> None:
    subagent_tool_call = json.dumps({
        "type": "assistant",
        "subagent_type": "claude",
        "parent_tool_use_id": "agent-call-1",
        "message": {"content": [{"type": "tool_use", "name": "Bash"}]},
    })
    subagent_tool_result = json.dumps({
        "type": "user",
        "subagent_type": "claude",
        "parent_tool_use_id": "agent-call-1",
        "message": {"content": [{
            "type": "tool_result", "content": "tests completed",
        }]},
    })
    unbound_tool_result = json.dumps({
        "type": "user",
        "message": {"content": [{
            "type": "tool_result", "content": "not a subagent event",
        }]},
    })

    assert watchdog._meaningful_stream_activity(
        [subagent_tool_call], terminal_seen=False
    ) == (True, False)
    assert watchdog._meaningful_stream_activity(
        [subagent_tool_result], terminal_seen=False
    ) == (True, False)
    assert watchdog._meaningful_stream_activity(
        [unbound_tool_result], terminal_seen=False
    ) == (False, False)


def _main_args(
    root: Path,
    *,
    max_runtime: str = "",
    max_idle: str = "100",
    max_protocol: str = "100",
    max_polls: str = "100",
) -> list[str]:
    output = root / "host.jsonl"
    return [
        str(root),
        str(os.getpid()),
        process_control.process_start_identity(os.getpid()) or "unknown",
        str(root / "host-control.sock"),
        str(output),
        max_idle,
        max_runtime,
        max_protocol,
        max_polls,
        "NATIVE_WORKER_STOP_FORBIDDEN",
        str(root / "idle.marker"),
        str(root / "timeout.marker"),
        str(root / "protocol.marker"),
        str(root / "poll.marker"),
        str(root),
        "0",
    ]


def test_protocol_refusal_count_deduplicates_a_single_jsonl_event() -> None:
    refusal = "已阻止读取 Worker prompt"
    event = json.dumps(
        {
            "type": "user",
            "message": {"content": [{
                "type": "tool_result", "is_error": True, "content": refusal,
            }]},
        },
        ensure_ascii=False,
    )
    pattern = re.compile("已阻止读取 Worker prompt")

    assert watchdog._count_protocol_refusals([event], pattern) == 1
    assert watchdog._count_protocol_refusals([event, event], pattern) == 2


def test_protocol_refusal_count_ignores_code_mentions_in_successful_tool_result() -> None:
    event = json.dumps(
        {
            "type": "user",
            "message": {"content": [{
                "type": "tool_result",
                "is_error": False,
                "content": (
                    "合同说明：NATIVE_LAUNCH_PROMPT_MISMATCH 时需读取当前 Action 后重试。"
                ),
            }]},
        },
        ensure_ascii=False,
    )

    assert watchdog._count_protocol_refusals(
        [event], re.compile("NATIVE_LAUNCH_PROMPT_MISMATCH")
    ) == 0


def test_protocol_refusal_categories_are_allowlisted_and_ignore_non_failures() -> None:
    private_marker = "fixture-private-marker-do-not-print"
    events = [
        json.dumps({
            "type": "user",
            "message": {"content": [{
                "type": "tool_result",
                "is_error": True,
                "content": f"NATIVE_LAUNCH_PROMPT_MISMATCH {private_marker}",
            }]},
        }),
        json.dumps({
            "type": "user",
            "message": {"content": [{
                "type": "tool_result",
                "is_error": True,
                "content": f"Blocked by hook {private_marker}",
            }]},
        }),
        json.dumps({
            "type": "user",
            "message": {"content": [{
                "type": "tool_result",
                "is_error": False,
                "content": "NATIVE_LAUNCH_PROMPT_MISMATCH",
            }]},
        }),
    ]

    categories = protocol_refusals.protocol_refusal_categories(
        events,
        re.compile("NATIVE_LAUNCH_PROMPT_MISMATCH|Blocked by hook"),
    )

    assert categories == {
        "hook_blocked": 1,
        "native_launch_prompt_mismatch": 1,
    }
    assert private_marker not in repr(categories)


def test_protocol_refusal_count_accepts_explicit_failed_tool_output() -> None:
    event = json.dumps({
        "type": "item.completed",
        "item": {
            "type": "tool_call_output",
            "status": "failed",
            "output": "NATIVE_LAUNCH_PROMPT_MISMATCH",
        },
    })

    assert watchdog._count_protocol_refusals(
        [event], re.compile("NATIVE_LAUNCH_PROMPT_MISMATCH")
    ) == 1


def test_protocol_refusal_count_ignores_top_level_synthetic_stop_hook_feedback() -> None:
    event = json.dumps({
        "type": "user",
        "isSynthetic": True,
        "parent_tool_use_id": None,
        "message": {"content": [{
            "type": "text",
            "text": "Stop hook feedback:\nBlocked by hook",
        }]},
    })

    assert watchdog._count_protocol_refusals(
        [event], re.compile("Blocked by hook")
    ) == 0


def test_protocol_refusal_count_accepts_failed_host_tool_hook_result() -> None:
    event = json.dumps({
        "type": "user",
        "message": {"content": [{
            "type": "tool_result",
            "is_error": True,
            "content": "Blocked by hook",
        }]},
    })

    assert watchdog._count_protocol_refusals(
        [event], re.compile("Blocked by hook")
    ) == 1


def test_protocol_refusal_count_replays_redacted_claude_hook_event_fixture() -> None:
    """真实 Claude 拒绝事件的脱敏信封应被熔断逻辑识别。"""
    fixture = (
        Path(__file__).parent
        / "fixtures"
        / "host"
        / "claude_hook_refusal_event.jsonl"
    )
    event = fixture.read_text(encoding="utf-8").strip()

    assert watchdog._count_protocol_refusals(
        [event], re.compile("已阻止读取 Worker prompt")
    ) == 1


def test_protocol_refusal_count_ignores_nested_worker_result_in_successful_tool() -> None:
    nested = {
        "type": "tool_result",
        "is_error": True,
        "content": "Blocked by hook",
    }
    event = json.dumps({
        "type": "user",
        "message": {"content": [{
            "type": "tool_result",
            "is_error": False,
            "content": nested,
        }]},
    })

    assert watchdog._count_protocol_refusals(
        [event], re.compile("Blocked by hook")
    ) == 0


@pytest.mark.parametrize(
    "event",
    [
        {
            "type": "user",
            "isSynthetic": False,
            "parent_tool_use_id": None,
            "message": {"content": [{
                "type": "text",
                "text": "Stop hook feedback:\nBlocked by hook",
            }]},
        },
        {
            "type": "user",
            "isSynthetic": True,
            "parent_tool_use_id": "tool-123",
            "message": {"content": [{
                "type": "text",
                "text": "Stop hook feedback:\nBlocked by hook",
            }]},
        },
    ],
)
def test_protocol_refusal_count_ignores_non_host_hook_mentions(
    event: dict[str, object],
) -> None:
    assert watchdog._count_protocol_refusals(
        [json.dumps(event)], re.compile("Blocked by hook")
    ) == 0


def test_protocol_refusal_count_counts_distinct_failures_in_one_jsonl_event() -> None:
    marker = "NATIVE_LAUNCH_PROMPT_MISMATCH"
    event = json.dumps({
        "type": "user",
        "message": {"content": [
            {"type": "tool_result", "is_error": True, "content": marker},
            {"type": "tool_result", "is_error": True, "content": marker},
        ]},
    })

    assert watchdog._count_protocol_refusals([event], re.compile(marker)) == 2


def test_protocol_refusal_count_counts_one_failure_once_when_marker_repeats() -> None:
    marker = "NATIVE_LAUNCH_PROMPT_MISMATCH"
    event = json.dumps({
        "type": "user",
        "message": {"content": [{
            "type": "tool_result",
            "is_error": True,
            "content": f"{marker}; {marker}",
        }]},
    })

    assert watchdog._count_protocol_refusals([event], re.compile(marker)) == 1


def test_protocol_refusal_count_does_not_count_nested_marker_twice() -> None:
    marker = "NATIVE_LAUNCH_PROMPT_MISMATCH"
    nested = json.dumps({
        "type": "tool_result",
        "is_error": True,
        "content": marker,
    })
    event = json.dumps({
        "type": "user",
        "message": {"content": [{
            "type": "tool_result",
            "is_error": True,
            "content": f"outer refusal {marker}; nested={nested}",
        }]},
    })

    assert watchdog._count_protocol_refusals([event], re.compile(marker)) == 1


def test_protocol_refusal_count_ignores_malformed_json() -> None:
    marker = "NATIVE_LAUNCH_PROMPT_MISMATCH"

    assert watchdog._count_protocol_refusals(
        [f'{{"type":"tool_result","is_error":true,"content":"{marker}"'],
        re.compile(marker),
    ) == 0


@pytest.mark.parametrize(
    ("kind", "kwargs", "marker"),
    [
        ("runtime", {"max_runtime": "1"}, "timeout.marker"),
        ("idle", {"max_idle": "1"}, "idle.marker"),
        ("protocol", {"max_protocol": "1"}, "protocol.marker"),
        ("poll", {"max_polls": "1"}, "poll.marker"),
    ],
)
def test_main_terminates_only_through_bounded_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    kwargs: dict[str, str],
    marker: str,
) -> None:
    (tmp_path / "host.jsonl").write_text(
        json.dumps({
            "type": "user",
            "message": {"content": [{
                "type": "tool_result",
                "is_error": True,
                "content": "NATIVE_WORKER_STOP_FORBIDDEN",
            }]},
        }) + "\n"
        if kind == "protocol"
        else "dev-loop --resume 12345678-1234-1234-1234-123456789abc\n"
        if kind == "poll"
        else '{"type":"item.completed","item":{"type":"agent_message"}}'
        if kind == "runtime"
        else "",
        encoding="utf-8",
    )
    if kind == "idle":
        _write_lease(tmp_path, platform="codex")
    alive_checks = iter((True, True, False))
    monkeypatch.setattr(watchdog, "_expected_process_alive", lambda *_: next(alive_checks))
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)
    monkeypatch.setattr(watchdog.time, "sleep", lambda _: None)
    clock = iter((0.0, 2.0, 2.0))
    monkeypatch.setattr(watchdog.time, "monotonic", lambda: next(clock))
    captured: list[Path] = []
    monkeypatch.setattr(
        watchdog,
        "_terminate",
        lambda _pid, marker_path, **_kwargs: captured.append(marker_path),
    )
    diagnostics = tmp_path / "watchdog.jsonl"
    args = _main_args(tmp_path, **kwargs)
    args.extend(("--diagnostics-file", str(diagnostics)))

    assert watchdog.main(args) == 0
    assert captured and captured[0].name == marker
    stop = next(
        record
        for record in map(json.loads, diagnostics.read_text().splitlines())
        if record["event"] == "stop_requested"
    )
    assert stop["elapsed_seconds"] == 2.0


def test_main_keeps_monitoring_when_stop_request_is_unconfirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "host.jsonl").write_text("", encoding="utf-8")
    alive_checks = iter((True, True, False))
    checked: list[int] = []

    def process_alive(*_args: object) -> bool:
        checked.append(1)
        return next(alive_checks)

    monkeypatch.setattr(
        watchdog, "_expected_process_alive", process_alive
    )
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)
    monkeypatch.setattr(watchdog.time, "sleep", lambda _: None)
    clock = iter((0.0, 2.0, 2.0))
    monkeypatch.setattr(watchdog.time, "monotonic", lambda: next(clock))
    requests: list[Path] = []

    def reject_stop(_pid: int, marker: Path, **_kwargs: object) -> bool:
        requests.append(marker)
        return False

    monkeypatch.setattr(watchdog, "_terminate", reject_stop)

    assert watchdog.main(_main_args(tmp_path, max_idle="1")) == 0
    assert requests == [tmp_path / "idle.marker"]
    assert len(checked) == 3


def test_main_retries_unconfirmed_stop_and_records_each_bounded_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "host.jsonl").write_text("", encoding="utf-8")
    alive_checks = iter((True,) * 6 + (False,))
    monkeypatch.setattr(
        watchdog, "_expected_process_alive", lambda *_: next(alive_checks)
    )
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)
    monkeypatch.setattr(watchdog.time, "sleep", lambda _: None)
    times = iter((0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0))
    monkeypatch.setattr(watchdog.time, "monotonic", lambda: next(times))
    stop_results = iter((False, True))
    requests: list[Path] = []

    def request_stop(_pid: int, marker: Path, **_kwargs: object) -> bool:
        requests.append(marker)
        return next(stop_results)

    monkeypatch.setattr(watchdog, "_terminate", request_stop)
    diagnostics = tmp_path / "watchdog.jsonl"
    args = _main_args(tmp_path, max_idle="1")
    args.extend(("--diagnostics-file", str(diagnostics)))

    assert watchdog.main(args) == 0
    records = [json.loads(line) for line in diagnostics.read_text().splitlines()]
    stop_records = [record for record in records if record["event"] == "stop_requested"]
    assert requests == [tmp_path / "idle.marker"] * 2
    assert [record["stop_attempt"] for record in stop_records] == [1, 2]
    assert [record["stop_confirmed"] for record in stop_records] == [False, True]


def test_watchdog_diagnostics_reserves_capacity_for_final_stop_record(
    tmp_path: Path,
) -> None:
    path = tmp_path / "watchdog.jsonl"
    diagnostics = watchdog.WatchdogDiagnostics(
        path, started=0.0, max_idle=10.0, max_runtime=None
    )
    diagnostics.MAX_RECORDS = 4
    diagnostics.TERMINAL_RECORD_RESERVE = 1
    diagnostics.HEARTBEAT_SECONDS = 0.0
    diagnostics.started(output_bytes=0)
    for now in (1.0, 2.0, 3.0):
        diagnostics.observe(
            now=now,
            idle_age=now,
            output_bytes=0,
            state_changed=False,
            native_wait_active=False,
        )
    marker = tmp_path / "idle.marker"
    diagnostics.request_stop(
        marker,
        markers={"idle": marker},
        terminate=lambda: True,
    )
    diagnostics.close()

    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(records) == 4
    assert records[-1]["event"] == "stop_requested"
    assert records[-1]["stop_confirmed"] is True


def test_main_caps_stop_retries_and_records_exhaustion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "host.jsonl").write_text("", encoding="utf-8")
    alive_checks = iter((True,) * 17 + (False,))
    monkeypatch.setattr(
        watchdog, "_expected_process_alive", lambda *_: next(alive_checks)
    )
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)
    monkeypatch.setattr(watchdog.time, "sleep", lambda _: None)
    times = iter(float(value) for value in range(18))
    monkeypatch.setattr(watchdog.time, "monotonic", lambda: next(times))
    requests: list[Path] = []

    def reject_stop(_pid: int, marker: Path, **_kwargs: object) -> bool:
        requests.append(marker)
        return False

    monkeypatch.setattr(watchdog, "_terminate", reject_stop)
    diagnostics = tmp_path / "watchdog.jsonl"
    args = _main_args(tmp_path, max_idle="1")
    args.extend(("--diagnostics-file", str(diagnostics)))

    assert watchdog.main(args) == 0
    records = [json.loads(line) for line in diagnostics.read_text().splitlines()]
    attempts = [record for record in records if record["event"] == "stop_requested"]
    assert len(requests) == watchdog.WatchdogDiagnostics.MAX_STOP_ATTEMPTS
    assert [record["stop_attempt"] for record in attempts] == [1, 2, 3]
    assert records[-1]["event"] == "stop_exhausted"


def test_main_handles_output_race_and_truncation_without_exiting_watchdog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "host.jsonl"
    state_calls = 0

    def state_signature(_: Path) -> tuple[tuple[str, str, int], ...]:
        nonlocal state_calls
        state_calls += 1
        if state_calls == 2:
            output.write_text('{"type":"item.completed","item":{"type":"agent_message"}}', encoding="utf-8")
        elif state_calls == 3:
            output.write_text("", encoding="utf-8")
        return () if state_calls != 2 else (("changed", "1", 1),)

    alive = iter((True, True, True, False))
    monkeypatch.setattr(watchdog, "_expected_process_alive", lambda *_: next(alive))
    monkeypatch.setattr(watchdog, "_state_signature", state_signature)
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)
    monkeypatch.setattr(watchdog.time, "sleep", lambda _: None)
    monkeypatch.setattr(watchdog.time, "monotonic", iter((0.0, 1.0, 2.0, 3.0)).__next__)

    assert watchdog.main(_main_args(tmp_path, max_idle="100")) == 0
    assert state_calls == 4


def test_main_bounds_startup_without_active_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """首个 init 前无租约也必须受宿主 idle 上限约束。"""

    monkeypatch.setattr(
        watchdog, "_expected_process_alive", lambda *_: next(alive_checks)
    )
    alive_checks = iter((True, True, False))
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)
    monkeypatch.setattr(watchdog.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        watchdog.time,
        "monotonic",
        iter((0.0, 2.0, 2.0)).__next__,
    )
    captured: list[Path] = []
    monkeypatch.setattr(
        watchdog,
        "_terminate",
        lambda _pid, marker_path, **_kwargs: captured.append(marker_path),
    )

    assert watchdog.main(_main_args(tmp_path, max_idle="1")) == 0
    assert captured and captured[0].name == "idle.marker"


def test_main_bounds_claude_startup_with_lease_but_no_worker_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude lease 的启动宽限结束后，静默宿主仍必须受 idle 上限约束。"""

    _write_lease(tmp_path)
    monkeypatch.setenv("AE_HOST_PLATFORM", "claude-code")
    elapsed = 0.0
    alive_checks = iter((True, True, True, True, True, False))
    monkeypatch.setattr(
        watchdog, "_expected_process_alive", lambda *_: next(alive_checks)
    )
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())

    def advance_clock(_seconds: float) -> None:
        nonlocal elapsed
        elapsed += 1.0

    monkeypatch.setattr(watchdog.time, "sleep", advance_clock)
    monkeypatch.setattr(watchdog.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(watchdog.time, "time", lambda: 1000.0 + elapsed)
    captured: list[Path] = []
    monkeypatch.setattr(
        watchdog,
        "_terminate",
        lambda _pid, marker_path, **_kwargs: captured.append(marker_path) or True,
    )
    args = _main_args(tmp_path, max_idle="1")
    args[-1] = "1000"

    assert watchdog.main(args) == 0
    assert elapsed >= 4.0
    assert captured == [tmp_path / "idle.marker"]


def test_main_writes_privacy_safe_watchdog_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elapsed = 0.0
    alive_checks = iter((True,) * 63 + (False,))
    monkeypatch.setattr(
        watchdog, "_expected_process_alive", lambda *_: next(alive_checks)
    )
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: True)

    def advance_clock(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(watchdog.time, "sleep", advance_clock)
    monkeypatch.setattr(watchdog.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(watchdog.time, "time", lambda: 1000.0 + elapsed)
    stopped: list[Path] = []
    monkeypatch.setattr(
        watchdog,
        "_terminate",
        lambda _pid, marker, **_kwargs: stopped.append(marker) or True,
    )
    diagnostics = tmp_path / "host.jsonl.watchdog.jsonl"
    args = _main_args(tmp_path, max_idle="100", max_runtime="61")
    args.extend(("--diagnostics-file", str(diagnostics)))

    assert watchdog.main(args) == 0

    records = [
        json.loads(line)
        for line in diagnostics.read_text(encoding="utf-8").splitlines()
    ]
    assert [record["event"] for record in records] == [
        "started",
        "heartbeat",
        "heartbeat",
        "heartbeat",
        "stop_requested",
    ]
    assert records[1]["native_wait_active"] is True
    assert records[1]["output_bytes"] == 0
    assert records[-1]["stop_confirmed"] is True
    allowed_keys = {
        "event",
        "elapsed_seconds",
        "idle_age_seconds",
        "output_bytes",
        "state_changed",
        "native_wait_active",
        "max_idle_seconds",
        "max_runtime_seconds",
        "stop_marker",
        "stop_confirmed",
        "stop_attempt",
    }
    assert all(set(record) <= allowed_keys for record in records)
    assert stopped == [tmp_path / "timeout.marker"]


def test_main_handles_attempt_output_open_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "host.jsonl"
    output.write_text(
        '{"type":"item.completed","item":{"type":"agent_message"}}',
        encoding="utf-8",
    )
    original_open = Path.open

    def open_with_race(path: Path, *args: object, **kwargs: object):
        if path == output:
            raise OSError("vanished")
        return original_open(path, *args, **kwargs)

    alive_checks = iter((True, True, False))
    monkeypatch.setattr(watchdog, "_expected_process_alive", lambda *_: next(alive_checks))
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)
    monkeypatch.setattr(watchdog.time, "sleep", lambda _: None)
    monkeypatch.setattr(watchdog.time, "monotonic", iter((0.0, 2.0, 2.0)).__next__)
    monkeypatch.setattr(Path, "open", open_with_race)
    captured: list[Path] = []
    monkeypatch.setattr(
        watchdog,
        "_terminate",
        lambda _pid, path, **_kwargs: captured.append(path),
    )

    assert watchdog.main(_main_args(tmp_path, max_runtime="1", max_idle="100")) == 0
    assert captured and captured[0].name == "timeout.marker"


def test_main_tolerates_missing_attempt_output_before_runtime_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alive_checks = iter((True, True, False))
    monkeypatch.setattr(watchdog, "_expected_process_alive", lambda *_: next(alive_checks))
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)
    monkeypatch.setattr(watchdog.time, "sleep", lambda _: None)
    monkeypatch.setattr(watchdog.time, "monotonic", iter((0.0, 2.0, 2.0)).__next__)
    captured: list[Path] = []
    monkeypatch.setattr(
        watchdog,
        "_terminate",
        lambda _pid, path, **_kwargs: captured.append(path),
    )

    assert watchdog.main(
        _main_args(tmp_path, max_runtime="1", max_idle="100")
    ) == 0
    assert captured and captured[0].name == "timeout.marker"


def test_run_runtime_ignores_forward_wall_clock_jump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elapsed = 0.0
    alive_checks = iter((True, True, False))
    monkeypatch.setattr(watchdog, "_expected_process_alive", lambda *_: next(alive_checks))
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)

    def advance_clock(_seconds: float) -> None:
        nonlocal elapsed
        elapsed += 1.0

    monkeypatch.setattr(watchdog.time, "sleep", advance_clock)
    monkeypatch.setattr(watchdog.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(watchdog.time, "time", lambda: 1000.0 + elapsed + 3600.0)
    stopped: list[Path] = []
    monkeypatch.setattr(
        watchdog,
        "_terminate",
        lambda _pid, marker, **_kwargs: stopped.append(marker) or True,
    )
    args = _main_args(tmp_path, max_runtime="10", max_idle="100")
    args.append("0")

    assert watchdog.main(args) == 0
    assert elapsed == 2.0
    assert stopped == []


def test_run_runtime_still_expires_after_wall_clock_moves_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elapsed = 0.0
    alive_checks = iter((True, True, False))
    monkeypatch.setattr(watchdog, "_expected_process_alive", lambda *_: next(alive_checks))
    monkeypatch.setattr(watchdog, "_state_signature", lambda _root: ())
    monkeypatch.setattr(watchdog, "_native_sync_wait_active", lambda **_: False)

    def advance_clock(_seconds: float) -> None:
        nonlocal elapsed
        elapsed += 2.0

    monkeypatch.setattr(watchdog.time, "sleep", advance_clock)
    monkeypatch.setattr(watchdog.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(watchdog.time, "time", lambda: 1000.0 + elapsed - 3600.0)
    stopped: list[Path] = []
    monkeypatch.setattr(
        watchdog,
        "_terminate",
        lambda _pid, marker, **_kwargs: stopped.append(marker) or True,
    )
    args = _main_args(tmp_path, max_runtime="3", max_idle="100")
    args.append("0")

    assert watchdog.main(args) == 0
    assert stopped == [tmp_path / "timeout.marker"]
