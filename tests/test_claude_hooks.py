"""Claude PostToolUse 原生 Worker 证据捕获测试。"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest


def _worker(root: Path) -> dict[str, object]:
    return {
        "worker_id": "architect-0",
        "native_result_path": ".ae-state/host-runtime/native-results/architect.json",
    }


def _bind_worker(root: Path, worker: dict[str, object]) -> dict[str, object]:
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.path_contract import worker_native_result_path
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        fencing_token_for,
    )

    worker_id = str(worker["worker_id"])
    session_id = "claude-session"
    worker.update({
        "execution_generation": 1,
        "fencing_token": worker_fencing_token("action-1", worker_id, 1),
        "native_result_path": worker_native_result_path("action-1", worker_id, 1),
    })
    HostRunLeaseStore(root).save(HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="claude-code", host_session_id=session_id, build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    ))
    return worker


def test_session_end_defers_stop_report_to_outer_host_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """外层适配器存在时，Hook 不能先消费退出租约。"""

    from auto_engineering.host import claude_hooks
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
    monkeypatch.setenv("AE_HOST_ADAPTER_ACTIVE", "1")
    output = StringIO()

    assert claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "StopFailure",
            "cwd": str(tmp_path),
            "session_id": "session-1",
            "reason": "unknown",
        })),
        output,
    ) == 0

    assert HostRunLeaseStore(tmp_path).load() is not None
    assert list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")) == []


def test_session_end_defers_when_adapter_lock_is_live_without_environment_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有效适配器锁应能兜住 Hook 子进程未继承环境标记的情况。"""

    from auto_engineering.host import claude_hooks
    from auto_engineering.host.process_identity import process_start_identity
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
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    host = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        owner_identity = process_start_identity(os.getpid())
        host_identity = process_start_identity(host.pid)
        if owner_identity is None or host_identity is None:
            pytest.skip("当前平台不能读取适配器或宿主进程身份")
        (lock_dir / "owner.pid").write_text(str(os.getpid()), encoding="ascii")
        (lock_dir / "owner.identity").write_text(owner_identity, encoding="ascii")
        (lock_dir / "host.pid").write_text(str(host.pid), encoding="ascii")
        (lock_dir / "host.identity").write_text(host_identity, encoding="ascii")
        monkeypatch.delenv("AE_HOST_ADAPTER_ACTIVE", raising=False)
        output = StringIO()

        assert claude_hooks.main(StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-1",
        })), output) == 0

        assert "退出事实交由外层宿主边界记录" in output.getvalue()
        assert HostRunLeaseStore(tmp_path).load() is not None
        assert list((lock_dir.parent / "stop-reports").glob("*.json")) == []
    finally:
        host.terminate()
        host.wait(timeout=5)


def test_session_end_does_not_defer_for_adapter_lock_with_wrong_host_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不匹配的宿主身份不能阻止 Hook 正常收尾租约。"""

    from auto_engineering.host import claude_hooks
    from auto_engineering.host.process_identity import process_start_identity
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
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    owner_identity = process_start_identity(os.getpid())
    assert owner_identity is not None
    (lock_dir / "owner.pid").write_text(str(os.getpid()), encoding="ascii")
    (lock_dir / "owner.identity").write_text(owner_identity, encoding="ascii")
    (lock_dir / "host.pid").write_text(str(os.getpid()), encoding="ascii")
    (lock_dir / "host.identity").write_text("stale-host-identity", encoding="ascii")
    monkeypatch.delenv("AE_HOST_ADAPTER_ACTIVE", raising=False)
    output = StringIO()

    assert claude_hooks.main(StringIO(json.dumps({
        "hook_event_name": "SessionEnd",
        "cwd": str(tmp_path),
        "session_id": "session-1",
    })), output) == 0

    assert "退出事实交由外层宿主边界记录" not in output.getvalue()
    reports = list((lock_dir.parent / "stop-reports").glob("*.json"))
    assert len(reports) == 1
    assert json.loads(reports[0].read_text(encoding="utf-8"))["last_host_observation"][
        "event"
    ] == "SessionEnd"


def test_subagent_stop_records_only_action_bound_terminal_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import claude_hooks
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        fencing_token_for,
    )

    session_id = "claude-session"
    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="claude-code", host_session_id=session_id, build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    ))
    worker = {
        **_worker(tmp_path),
        "execution_generation": 1,
        "fencing_token": worker_fencing_token("action-1", "architect-0", 1),
    }
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text(
        json.dumps({"agentId": "agent-123", "status": "async_launched"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )

    payload = {
        "hook_event_name": "SubagentStop",
        "cwd": str(tmp_path),
        "session_id": session_id,
        "agent_id": "agent-123",
        "last_assistant_message": "not a business outcome",
    }
    for _ in range(2):
        output = StringIO()
        assert claude_hooks.main(StringIO(json.dumps(payload)), output) == 0

    observation = json.loads(
        (tmp_path / ".ae-state/host-runtime/worker-observations/"
         "action-1-architect-0-g1.json").read_text(encoding="utf-8")
    )
    assert observation["native_status"] == "completed"
    assert observation["native_worker_handle"] == "agent-123"
    assert observation["owner_known"] is True
    assert "last_assistant_message" not in observation


def test_subagent_stop_failure_logs_stable_code_without_changing_hook_output(
    tmp_path: Path,
) -> None:
    from auto_engineering.host import claude_hooks

    output = StringIO()
    error = StringIO()
    result = claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "SubagentStop",
            "cwd": str(tmp_path),
            "session_id": "session-1",
        })),
        output,
        error,
    )

    assert result == 0
    response = json.loads(output.getvalue())
    assert response == {
        "systemMessage": "Auto-Engineering Worker 终态观察未记录：Hook 身份字段缺失",
    }
    assert error.getvalue() == (
        "AE_CLAUDE_SUBAGENT_STOP_FAILURE:AE_CLAUDE_SUBAGENT_STOP_IDENTITY_MISSING\n"
    )


def test_subagent_stop_ignores_ambiguous_or_wrong_session_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import claude_hooks
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        fencing_token_for,
    )

    session_id = "claude-session"
    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="claude-code", host_session_id=session_id, build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    ))
    workers = []
    for index in range(2):
        worker = {
            **_worker(tmp_path),
            "worker_id": f"architect-{index}",
            "native_result_path": f".ae-state/host-runtime/native-results/{index}.json",
            "execution_generation": 1,
            "fencing_token": f"{index + 1:x}" * 64,
        }
        path = tmp_path / str(worker["native_result_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"agentId": "agent-123"}), encoding="utf-8")
        workers.append(worker)
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: workers,
    )

    for event_session in (session_id, "other-session"):
        assert claude_hooks.main(StringIO(json.dumps({
            "hook_event_name": "SubagentStop", "cwd": str(tmp_path),
            "session_id": event_session, "agent_id": "agent-123",
        })), StringIO()) == 0

    assert not (tmp_path / ".ae-state/host-runtime/worker-observations").exists()
    pending = tmp_path / ".ae-state/host-runtime/pending-subagent-stops"
    assert len(list(pending.glob("*.json"))) == 1


def test_subagent_stop_before_agent_post_tool_is_reconciled_by_exact_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import claude_hooks
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        fencing_token_for,
    )

    session_id = "claude-session"
    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="claude-code", host_session_id=session_id, build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    ))
    worker = {
        **_worker(tmp_path),
        "execution_generation": 1,
        "fencing_token": worker_fencing_token("action-1", "architect-0", 1),
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    stop_payload = {
        "hook_event_name": "SubagentStop",
        "cwd": str(tmp_path),
        "session_id": session_id,
        "agent_id": "agent-123",
    }
    # 实际 Claude 顺序：SubagentStop 先到，此时尚无 Agent PostToolUse 结果文件。
    assert claude_hooks.main(StringIO(json.dumps(stop_payload)), StringIO()) == 0
    assert not (tmp_path / ".ae-state/host-runtime/worker-observations").exists()

    prompt = (
        "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\nVERBATIM=1;NO_EXTRA\n"
        '{"worker_id":"architect-0","outcome_path":"private.json"}'
    )
    post_payload = {
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "session_id": session_id,
        "tool_name": "Agent",
        "tool_input": {"prompt": prompt},
        "tool_response": {"agentId": "agent-123", "status": "async_launched"},
    }
    assert claude_hooks.main(StringIO(json.dumps(post_payload)), StringIO()) == 0

    observation = json.loads(
        (tmp_path / ".ae-state/host-runtime/worker-observations/"
         "action-1-architect-0-g1.json").read_text(encoding="utf-8")
    )
    assert observation["native_status"] == "completed"
    assert observation["native_worker_handle"] == "agent-123"
    assert observation["owner_known"] is True


def test_agent_post_tool_without_response_does_not_erase_subagent_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import claude_hooks

    worker = _bind_worker(tmp_path, _worker(tmp_path))
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    assert claude_hooks._record_native_observation(
        root=tmp_path,
        worker=worker,
        native_status="running",
        owner_known=True,
        native_worker_handle="agent-123",
    )
    stop_payload = {
        "hook_event_name": "SubagentStop",
        "cwd": str(tmp_path),
        "session_id": "claude-session",
        "agent_id": "agent-123",
    }
    assert claude_hooks.main(StringIO(json.dumps(stop_payload)), StringIO()) == 0

    prompt = (
        "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\nVERBATIM=1;NO_EXTRA\n"
        '{"worker_id":"architect-0","outcome_path":"private.json"}'
    )
    output = StringIO()
    assert claude_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "session_id": "claude-session",
        "tool_name": "Agent",
        "tool_input": {"prompt": prompt},
    })), output) == 0

    observation_path = (
        tmp_path / ".ae-state/host-runtime/worker-observations/"
        "action-1-architect-0-g1.json"
    )
    observation = json.loads(observation_path.read_text(encoding="utf-8"))
    assert observation["native_status"] == "completed"
    assert observation["native_worker_handle"] == "agent-123"
    assert "原生回包缺失" in json.loads(output.getvalue())["systemMessage"]
    assert not (tmp_path / str(worker["native_result_path"])).exists()
    diagnostic_path = (
        tmp_path / ".ae-state/host-runtime/native-result-diagnostics/"
        "action-1-architect-0-g1.json"
    )
    diagnostic = json.loads(diagnostic_path.read_text(encoding="utf-8"))
    assert diagnostic["reason_code"] == "POST_TOOL_RESPONSE_MISSING"
    assert diagnostic["action_message_id"] == "action-1"
    assert diagnostic["worker_id"] == "architect-0"
    assert "content" not in diagnostic


def test_pending_subagent_stop_cannot_cross_action_or_generation(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.claude_subagent_stop import (
        reconcile_pending_subagent_stop,
        record_pending_subagent_stop,
    )
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        fencing_token_for,
    )

    session_id = "claude-session"
    leases = HostRunLeaseStore(tmp_path)
    lease = HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="claude-code", host_session_id=session_id, build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    )
    leases.save(lease)
    worker = {
        **_worker(tmp_path),
        "execution_generation": 1,
        "fencing_token": worker_fencing_token("action-1", "architect-0", 1),
    }
    assert record_pending_subagent_stop(
        tmp_path,
        platform="claude-code",
        session_id=session_id,
        action_message_id="action-1",
        build_id="build-1",
        execution_generation=1,
        host_fencing_token=lease.fencing_token,
        native_worker_handle="agent-123",
    )
    assert record_pending_subagent_stop(
        tmp_path,
        platform="claude-code",
        session_id=session_id,
        action_message_id="action-1",
        build_id="build-1",
        execution_generation=1,
        host_fencing_token=lease.fencing_token,
        native_worker_handle="agent-123",
    )
    pending = tmp_path / ".ae-state/host-runtime/pending-subagent-stops"
    assert len(list(pending.glob("*.json"))) == 1
    assert not reconcile_pending_subagent_stop(
        tmp_path,
        platform="claude-code",
        session_id=session_id,
        action_message_id="action-1",
        build_id="build-1",
        worker={**worker, "fencing_token": "0" * 64},
        native_worker_handle="agent-123",
    )
    assert not (tmp_path / ".ae-state/host-runtime/worker-observations").exists()

    leases.save(HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-2",
        platform="claude-code", host_session_id=session_id, build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        execution_generation=2,
        fencing_token=fencing_token_for("action-2", session_id, 2),
    ))
    assert not reconcile_pending_subagent_stop(
        tmp_path,
        platform="claude-code",
        session_id=session_id,
        action_message_id="action-1",
        build_id="build-1",
        worker=worker,
        native_worker_handle="agent-123",
    )
    assert not (tmp_path / ".ae-state/host-runtime/worker-observations").exists()


def test_subagent_stop_uses_exact_stopped_owner_context_after_lease_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import claude_hooks
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.subagent_stop_observation import (
        StoppedOwnerWorkerContext,
    )

    worker = {
        **_worker(tmp_path),
        "execution_generation": 3,
        "fencing_token": worker_fencing_token("action-1", "architect-0", 3),
    }
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text(json.dumps({"agentId": "agent-late"}), encoding="utf-8")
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
    assert claude_hooks.main(StringIO(json.dumps({
        "hook_event_name": "SubagentStop", "cwd": str(tmp_path),
        "session_id": "old-owner", "agent_id": "agent-late",
    })), output) == 0

    observation = json.loads(
        (tmp_path / ".ae-state/host-runtime/worker-observations/"
         "action-1-architect-0-g3.json").read_text(encoding="utf-8")
    )
    assert observation["native_status"] == "completed"
    assert observation["native_worker_handle"] == "agent-late"


def test_post_tool_captures_agent_response_at_action_bound_path(
    tmp_path: Path, monkeypatch
) -> None:
    from auto_engineering.host import claude_hooks

    worker = _bind_worker(tmp_path, _worker(tmp_path))
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    prompt = (
        "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\n"
        "VERBATIM=1;NO_EXTRA\n"
        '{"worker_id":"architect-0","outcome_path":"private.json"}'
    )
    response = {"content": [{"type": "text", "text": '{"verdict":"APPROVE"}'}]}

    output = StringIO()
    assert claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PostToolUse",
            "cwd": str(tmp_path),
            "session_id": "claude-session",
            "tool_name": "Agent",
            "tool_input": {"prompt": prompt},
            "tool_response": response,
        })),
        output,
    ) == 0

    native_path = tmp_path / str(worker["native_result_path"])
    assert json.loads(native_path.read_text(encoding="utf-8")) == response
    assert "已固化" in json.loads(output.getvalue())["systemMessage"]


def test_pre_tool_hook_blocks_when_guard_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.host import claude_hooks

    def fail_guard(_payload: object) -> None:
        raise OSError("internal failure")

    monkeypatch.setattr("auto_engineering.host.claude_hook_dispatch._pre_tool_worker", fail_guard)
    output = StringIO()
    error = StringIO()

    result = claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PreToolUse",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "echo safe"},
        })),
        output,
        error,
    )

    assert result == 0
    response = json.loads(output.getvalue())
    assert response["decision"] == "block"
    assert response["reason_code"] == "AE_CLAUDE_HOOK_FAILURE"
    assert "安全跳过" not in response["systemMessage"]


@pytest.mark.parametrize("cwd,recorded", [(None, True), ("project", False)])
def test_pre_tool_hook_blocks_worker_when_start_observation_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cwd: str | None,
    recorded: bool,
) -> None:
    from auto_engineering.host import claude_hooks

    monkeypatch.setattr(
        "auto_engineering.host.claude_hook_dispatch._pre_tool_worker",
        lambda _payload: {"worker_id": "developer-0"},
    )
    monkeypatch.setattr(
        "auto_engineering.host.claude_hook_dispatch._record_native_observation",
        lambda **_kwargs: recorded,
    )
    output = StringIO()
    payload = {
        "hook_event_name": "PreToolUse",
        "cwd": cwd if cwd is None else str(tmp_path),
        "tool_name": "Agent",
        "tool_input": {"prompt": "native worker launch"},
    }

    assert claude_hooks.main(StringIO(json.dumps(payload)), output) == 0
    response = json.loads(output.getvalue())
    assert response["decision"] == "block"
    assert response["reason_code"] == "AE_CLAUDE_HOOK_OBSERVATION_FAILED"


@pytest.mark.parametrize(
    ("event_name", "expected_exit"),
    [("PostToolUse", 2), ("SubagentStop", 1)],
)
def test_evidence_hook_failure_is_not_reported_as_safe_skip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    event_name: str,
    expected_exit: int,
) -> None:
    from auto_engineering.host import claude_hooks

    def fail_capture(_payload: object) -> dict[str, object]:
        raise OSError("internal failure")

    handler = (
        "_capture_claude_post_tool"
        if event_name == "PostToolUse"
        else "_capture_claude_subagent_stop"
    )
    monkeypatch.setattr(
        f"auto_engineering.host.claude_hook_dispatch.{handler}", fail_capture,
    )
    output = StringIO()
    error = StringIO()

    result = claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": event_name,
            "cwd": str(tmp_path),
            "tool_name": "Agent" if event_name == "PostToolUse" else None,
        })),
        output,
        error,
    )

    assert result == expected_exit
    assert "AE_CLAUDE_HOOK_FAILURE" in error.getvalue()
    assert "安全跳过" not in error.getvalue()


@pytest.mark.parametrize("event_session", [None, "previous-session"])
def test_post_tool_rejects_missing_or_stale_session_before_writing_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event_session: str | None,
) -> None:
    from auto_engineering.host import claude_hooks

    worker = _bind_worker(tmp_path, _worker(tmp_path))
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    prompt = (
        "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\nVERBATIM=1;NO_EXTRA\n"
        '{"worker_id":"architect-0","outcome_path":"private.json"}'
    )
    payload = {
        "hook_event_name": "PostToolUse",
        "cwd": str(tmp_path),
        "tool_name": "Agent",
        "tool_input": {"prompt": prompt},
        "tool_response": {"content": [{"type": "text", "text": '{"verdict":"APPROVE"}'}]},
    }
    if event_session is not None:
        payload["session_id"] = event_session

    assert claude_hooks.main(StringIO(json.dumps(payload)), StringIO()) == 0

    native_path = tmp_path / str(worker["native_result_path"])
    assert not native_path.exists()
    assert not (tmp_path / ".ae-state/host-runtime/worker-observations").exists()


def test_post_tool_does_not_capture_non_agent_tools(tmp_path: Path, monkeypatch) -> None:
    from auto_engineering.host import claude_hooks

    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: (_ for _ in ()).throw(AssertionError("不应读取 Worker")),
    )
    output = StringIO()
    assert claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PostToolUse",
            "cwd": str(tmp_path),
            "tool_name": "Write",
            "tool_input": {},
        })),
        output,
    ) == 0
    assert "安全跳过" in json.loads(output.getvalue())["systemMessage"]


def test_task_output_replaces_async_agent_metadata_with_completed_output(
    tmp_path: Path, monkeypatch
) -> None:
    from auto_engineering.host import claude_hooks

    worker = _bind_worker(tmp_path, _worker(tmp_path))
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    agent_prompt = (
        "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\n"
        "VERBATIM=1;NO_EXTRA\n"
        '{"worker_id":"architect-0","outcome_path":"private.json"}'
    )
    agent_output = StringIO()
    claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PostToolUse",
            "cwd": str(tmp_path),
            "session_id": "claude-session",
            "tool_name": "Agent",
            "tool_input": {"prompt": agent_prompt},
            "tool_response": {"agentId": "agent-123", "status": "async_launched"},
        })),
        agent_output,
    )

    task_output = "<task_id>agent-123</task_id>\n<status>completed</status>\n<output>"
    task_output += '{"verdict":"APPROVE"}'
    task_output += "</output>"
    output = StringIO()
    assert claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PostToolUse",
            "cwd": str(tmp_path),
            "session_id": "claude-session",
            "tool_name": "TaskOutput",
            "tool_input": {"task_id": "agent-123"},
            "tool_response": task_output,
        })),
        output,
    ) == 0

    native_path = tmp_path / str(worker["native_result_path"])
    assert json.loads(native_path.read_text(encoding="utf-8")) == {
        "content": [{"type": "text", "text": '{"verdict":"APPROVE"}'}]
    }
    assert "已固化" in json.loads(output.getvalue())["systemMessage"]


def test_bound_async_agent_handle_is_observed_before_final_result_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """异步启动只记录句柄；最终 TaskOutput 正文首次写入结果路径并绑定摘要。"""

    from auto_engineering.host import claude_hooks
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.path_contract import worker_native_result_path
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        fencing_token_for,
    )

    session_id = "claude-session"
    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0", thread_id="thread-1", action_message_id="action-1",
        platform="claude-code", host_session_id=session_id, build_id="build-1",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    ))
    worker = {
        "worker_id": "architect-0",
        "execution_generation": 1,
        "fencing_token": worker_fencing_token("action-1", "architect-0", 1),
        "native_result_path": worker_native_result_path("action-1", "architect-0", 1),
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    prompt = (
        "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\n"
        "VERBATIM=1;NO_EXTRA\n"
        '{"worker_id":"architect-0","outcome_path":"private.json"}'
    )
    native_path = tmp_path / str(worker["native_result_path"])

    claude_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "session_id": session_id, "tool_name": "Agent",
        "tool_input": {"prompt": prompt},
        "tool_response": {"agentId": "agent-123", "status": "async_launched"},
    })), StringIO())

    observation_path = (
        tmp_path / ".ae-state/host-runtime/worker-observations/"
        "action-1-architect-0-g1.json"
    )
    observation = json.loads(observation_path.read_text(encoding="utf-8"))
    assert observation["native_worker_handle"] == "agent-123"
    assert not native_path.exists()

    final_text = '{"verdict":"APPROVE"}'
    response = {
        "content": [{"type": "text", "text": final_text}],
    }
    task_output = (
        "<task_id>agent-123</task_id>\n<status>completed</status>\n<output>"
        f"{final_text}</output>"
    )
    output = StringIO()
    assert claude_hooks.main(StringIO(json.dumps({
        "hook_event_name": "PostToolUse", "cwd": str(tmp_path),
        "session_id": session_id, "tool_name": "TaskOutput",
        "tool_input": {"task_id": "agent-123"}, "tool_response": task_output,
    })), output) == 0

    raw = (json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    assert native_path.read_bytes() == raw
    receipt = json.loads(
        native_path.with_name(f"{native_path.name}.capture.json").read_text()
    )
    assert receipt == {
        "schema_version": "1.0",
        "action_message_id": "action-1",
        "worker_id": "architect-0",
        "execution_generation": 1,
        "fencing_token": worker["fencing_token"],
        "content_sha256": hashlib.sha256(raw).hexdigest(),
    }


def test_task_output_running_observation_preserves_agent_handle(
    tmp_path: Path, monkeypatch
) -> None:
    from auto_engineering.host import claude_hooks

    worker = _worker(tmp_path)
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    metadata = {"agentId": "agent-123", "status": "async_launched"}
    native_path.write_text(json.dumps(metadata), encoding="utf-8")

    output = StringIO()
    assert claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PostToolUse",
            "cwd": str(tmp_path),
            "tool_name": "TaskOutput",
            "tool_input": {"task_id": "agent-123"},
            "tool_response": "<task_id>agent-123</task_id>\n<status>running</status>",
        })),
        output,
    ) == 0

    assert json.loads(native_path.read_text(encoding="utf-8")) == metadata
    assert "仍在运行" in json.loads(output.getvalue())["systemMessage"]


def test_task_output_unwraps_completed_object_envelope(
    tmp_path: Path, monkeypatch
) -> None:
    """对象格式 TaskOutput 只能固化 task.output，不得泄漏宿主信封。"""

    from auto_engineering.host import claude_hooks

    worker = _bind_worker(tmp_path, _worker(tmp_path))
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    agent_prompt = (
        "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\n"
        "VERBATIM=1;NO_EXTRA\n"
        '{"worker_id":"architect-0","outcome_path":"private.json"}'
    )
    claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PostToolUse",
            "cwd": str(tmp_path),
            "session_id": "claude-session",
            "tool_name": "Agent",
            "tool_input": {"prompt": agent_prompt},
            "tool_response": {"agentId": "agent-123", "status": "async_launched"},
        })),
        StringIO(),
    )

    output = StringIO()
    task_output = {
        "retrieval_status": "success",
        "task": {
            "task_id": "agent-123",
            "status": "completed",
            "output": "完成。```json\n{\"verdict\":\"APPROVE\"}\n```",
        },
    }
    assert claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PostToolUse",
            "cwd": str(tmp_path),
            "session_id": "claude-session",
            "tool_name": "TaskOutput",
            "tool_input": {"task_id": "agent-123"},
            "tool_response": task_output,
        })),
        output,
    ) == 0

    native_path = tmp_path / str(worker["native_result_path"])
    assert json.loads(native_path.read_text(encoding="utf-8")) == {
        "content": [{
            "type": "text",
            "text": "完成。```json\n{\"verdict\":\"APPROVE\"}\n```",
        }],
    }
    assert "已固化" in json.loads(output.getvalue())["systemMessage"]


@pytest.mark.parametrize("tool_name", ["Agent", "Task"])
def test_pre_tool_records_native_agent_running_observation(
    tmp_path: Path, monkeypatch, tool_name: str
) -> None:
    """Claude Agent 调用开始前必须留下当前 Action 的运行观察。"""

    from auto_engineering.host import claude_hooks
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        fencing_token_for,
    )

    session_id = "claude-session"
    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="claude-code",
        host_session_id=session_id,
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    ))
    worker = _bind_worker(tmp_path, _worker(tmp_path))
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    prompt = (
        "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\n"
        "VERBATIM=1;NO_EXTRA\n"
        '{"worker_id":"architect-0","outcome_path":"private.json"}'
    )

    output = StringIO()
    assert claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PreToolUse",
            "cwd": str(tmp_path),
            "tool_name": tool_name,
            "tool_input": {"prompt": prompt},
        })),
        output,
    ) == 0

    observation_path = (
        tmp_path / ".ae-state/host-runtime/worker-observations/"
        "action-1-architect-0-g1.json"
    )
    observation = json.loads(observation_path.read_text(encoding="utf-8"))
    assert observation["action_message_id"] == "action-1"
    assert observation["worker_id"] == "architect-0"
    assert observation["native_status"] == "running"
    assert observation["owner_known"] is False


def test_post_tool_agent_closes_running_observation(
    tmp_path: Path, monkeypatch
) -> None:
    """同步 Agent 结束后，旧 running 观察不得继续伪装活跃。"""

    from auto_engineering.host import claude_hooks
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
        fencing_token_for,
    )

    session_id = "claude-session"
    HostRunLeaseStore(tmp_path).save(HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="claude-code",
        host_session_id=session_id,
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    ))
    worker = _bind_worker(tmp_path, _worker(tmp_path))
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )
    prompt = (
        "AUTO_ENGINEERING_NATIVE_WORKER_LAUNCH_V1\n"
        "VERBATIM=1;NO_EXTRA\n"
        '{"worker_id":"architect-0","outcome_path":"private.json"}'
    )

    claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PreToolUse",
            "cwd": str(tmp_path),
            "tool_name": "Agent",
            "tool_input": {"prompt": prompt},
        })),
        StringIO(),
    )
    claude_hooks.main(
        StringIO(json.dumps({
            "hook_event_name": "PostToolUse",
            "cwd": str(tmp_path),
            "session_id": session_id,
            "tool_name": "Agent",
            "tool_input": {"prompt": prompt},
            "tool_response": {"content": [{"type": "text", "text": "{}"}]},
        })),
        StringIO(),
    )

    observation_path = (
        tmp_path / ".ae-state/host-runtime/worker-observations/"
        "action-1-architect-0-g1.json"
    )
    observation = json.loads(observation_path.read_text(encoding="utf-8"))
    assert observation["native_status"] == "unknown"
    assert observation["owner_known"] is False
