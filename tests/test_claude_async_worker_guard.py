"""Claude async Worker 必须先通过原生 TaskOutput 取回结果。"""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path

import pytest


def _dispatch(payload: dict[str, object]) -> tuple[int, str]:
    from auto_engineering.host.claude_hook_dispatch import main

    output = StringIO()
    result = main(StringIO(json.dumps(payload)), output)
    return result, output.getvalue()


def test_coordinator_must_retrieve_exact_async_worker_before_other_tools(
    tmp_path: Path, monkeypatch,
) -> None:
    worker = {
        "worker_id": "architect-0",
        "native_worker_handle": "agent-async-2",
        "native_worker_status": "completed",
        "native_result_path": ".ae-state/host-runtime/native-results/architect-g2.json",
    }
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )

    bash = {
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {"command": "echo continue"},
    }
    blocked = json.loads(_dispatch(bash)[1])
    assert blocked["decision"] == "block"
    assert blocked["reason_code"] == "AE_CLAUDE_TASK_OUTPUT_REQUIRED"
    assert "agent-async-2" in blocked["systemMessage"]

    wrong_handle = json.loads(_dispatch({
        **bash,
        "tool_name": "TaskOutput",
        "tool_input": {"task_id": "agent-async-1"},
    })[1])
    assert wrong_handle["reason_code"] == "AE_CLAUDE_TASK_OUTPUT_REQUIRED"

    assert _dispatch({
        **bash,
        "tool_name": "TaskOutput",
        "tool_input": {"task_id": "agent-async-2"},
    }) == (0, "")

    native_path = tmp_path / str(worker["native_result_path"])
    native_path.parent.mkdir(parents=True)
    native_path.write_text('{"result":"captured"}', encoding="utf-8")
    assert _dispatch(bash) == (0, "")


@pytest.mark.parametrize("status", ["running", "completed"])
@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("native_worker_handle", None),
        ("native_worker_handle", ""),
        ("native_worker_handle", 7),
        ("native_result_path", None),
        ("native_result_path", ""),
        ("native_result_path", 7),
    ],
)
def test_active_async_worker_with_incomplete_handoff_blocks_other_tools(
    tmp_path: Path,
    monkeypatch,
    status: str,
    field: str,
    invalid_value: object,
) -> None:
    worker = {
        "worker_id": "architect-0",
        "native_worker_handle": "agent-async-2",
        "native_worker_status": status,
        "native_result_path": ".ae-state/host-runtime/native-results/architect-g2.json",
    }
    worker[field] = invalid_value
    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        lambda **_: [worker],
    )

    result, output = _dispatch({
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {"command": "continue"},
    })

    assert result == 0
    assert output, "活跃 Worker 的交接字段不完整时必须输出阻断决定。"
    response = json.loads(output)
    assert response["decision"] == "block"
    assert response["reason_code"] == "AE_CLAUDE_TASK_HANDOFF_INVALID"


def test_async_worker_guard_does_not_block_subagent_tools(
    tmp_path: Path, monkeypatch,
) -> None:
    def unexpected_lookup(**_kwargs):
        raise AssertionError("subagent must not inspect the Coordinator lease")

    monkeypatch.setattr(
        "auto_engineering.host.native_launch_guard.active_native_workers",
        unexpected_lookup,
    )
    result, output = _dispatch({
        "hook_event_name": "PreToolUse",
        "cwd": str(tmp_path),
        "agent_id": "nested-worker",
        "tool_name": "Bash",
        "tool_input": {"command": "pytest"},
    })
    assert (result, output) == (0, "")
