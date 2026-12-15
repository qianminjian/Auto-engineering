"""受控恢复控制器只对自己持有的适配器发一次信号。"""

from __future__ import annotations

import json
import signal
import sys
from pathlib import Path

import pytest

from scripts.recovery_cutpoint_controller import (
    _main,
    attempt_recovery_interrupt,
    run_recovery_feasibility,
)


@pytest.mark.parametrize("disabled", ["AE_METRICS", "AE_TOKEN_TRACKING", None])
def test_recovery_checks_effective_usage_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    disabled: str | None,
) -> None:
    (tmp_path / "ae.toml").write_text(
        '[observability]\nmetrics = "1"\ntoken-tracking = "1"\n', encoding="utf-8",
    )
    for key in ("AE_METRICS", "AE_TOKEN_TRACKING"):
        monkeypatch.delenv(key, raising=False)
    if disabled:
        monkeypatch.setenv(disabled, "0")
    monkeypatch.setattr(sys, "argv", [
        "recovery_cutpoint_controller.py", "--project-root", str(tmp_path),
        "--plugin-root", str(tmp_path), "--output", str(tmp_path / "raw.jsonl"),
        "--expect-build-id", "test", "--host", "codex", "--", "codex",
    ])
    with pytest.raises(SystemExit) as error:
        _main()
    assert error.value.code == 2
    message = capsys.readouterr().err
    if disabled:
        assert "用量记录" in message and disabled in message
    else:
        assert "插件缺少适配器" in message
    assert not (tmp_path / "adapter.stdout.txt").exists()


class OwnedAdapter:
    def __init__(self, *, returncode: int | None = None) -> None:
        self.returncode = returncode
        self.signals: list[int] = []

    def poll(self) -> int | None:
        return self.returncode

    def send_signal(self, signum: int) -> None:
        self.signals.append(signum)

    def wait(self, timeout: float) -> int:
        assert timeout > 0
        self.returncode = 130
        return 130


def candidate() -> dict:
    return {
        "ready": True, "project_root": "/isolated/project",
        "build_id": "test-build", "platform": "claude-code",
        "host_session_id": "session-1", "thread_id": "thread-1",
        "action_message_id": "action-1", "execution_generation": 1,
        "fencing_token": "a" * 64, "worker_ids": ["architect-0"],
        "outcomes_sha256": "b" * 64,
    }


def test_changed_candidate_never_sends_signal(tmp_path: Path) -> None:
    process = OwnedAdapter()
    current = candidate()
    current["action_message_id"] = "next-action"

    result = attempt_recovery_interrupt(
        process=process, candidate=candidate(), observe=lambda: current,
        project_root=tmp_path, adapter_output=tmp_path / "host.jsonl",
    )

    assert result == {"status": "missed", "reason_code": "CUTPOINT_CHANGED"}
    assert process.signals == []


def test_confirmed_interrupt_requires_bound_stop_report(tmp_path: Path) -> None:
    process = OwnedAdapter()
    selected = candidate()
    selected["project_root"] = str(tmp_path.resolve())
    bridge = tmp_path / "host.jsonl.stop-report.json"
    bridge.write_text(json.dumps({
        "reason_code": "HOST_PROCESS_INTERRUPTED",
        "stop_report_path": "stop-report.json",
        "lease_cleared": True,
    }))
    (tmp_path / "stop-report.json").write_text(json.dumps({
        "reason_code": "HOST_PROCESS_INTERRUPTED",
        "thread_id": "thread-1", "action_message_id": "action-1",
        "lease_cleared": True,
        "termination_category": "host_process_exited_with_continue",
        "last_host_observation": {"event": "HostProcessExit"},
    }))

    result = attempt_recovery_interrupt(
        process=process, candidate=selected, observe=lambda: dict(selected),
        project_root=tmp_path, adapter_output=tmp_path / "host.jsonl",
    )

    assert result["status"] == "stop_confirmed"
    assert process.signals == [signal.SIGTERM]
    assert result["thread_id"] == "thread-1"
    assert result["action_message_id"] == "action-1"


def test_missing_stop_report_never_counts_as_confirmed(tmp_path: Path) -> None:
    process = OwnedAdapter()
    selected = candidate()
    selected["project_root"] = str(tmp_path.resolve())

    result = attempt_recovery_interrupt(
        process=process, candidate=selected, observe=lambda: dict(selected),
        project_root=tmp_path, adapter_output=tmp_path / "host.jsonl",
    )

    assert result == {"status": "unconfirmed", "reason_code": "STOP_REPORT_MISSING"}
    assert process.signals == [signal.SIGTERM]


def test_runner_rejects_other_build_without_signalling(tmp_path: Path) -> None:
    process = OwnedAdapter()
    selected = candidate()
    selected["project_root"] = str(tmp_path.resolve())
    selected["build_id"] = "another-build"

    result = run_recovery_feasibility(
        process=process,
        observe=lambda: {"active_action": {"stage": "architect"},
                         "recovery_cutpoint": selected},
        expected_build_id="test-build", expected_platform="claude-code",
        project_root=tmp_path, adapter_output=tmp_path / "host.jsonl",
        observation_timeout=0.1, poll_interval=0.01,
    )

    assert result["status"] == "missed"
    assert result["reason_code"] == "CUTPOINT_NOT_REACHED"
    assert process.signals == []


def test_runner_stops_once_at_architect_cutpoint(tmp_path: Path) -> None:
    process = OwnedAdapter()
    selected = candidate()
    selected["project_root"] = str(tmp_path.resolve())
    (tmp_path / "host.jsonl.stop-report.json").write_text(json.dumps({
        "reason_code": "HOST_PROCESS_INTERRUPTED",
        "stop_report_path": "stop-report.json", "lease_cleared": True,
    }))
    (tmp_path / "stop-report.json").write_text(json.dumps({
        "reason_code": "HOST_PROCESS_INTERRUPTED",
        "thread_id": "thread-1", "action_message_id": "action-1",
        "lease_cleared": True,
        "termination_category": "host_process_exited_with_continue",
        "last_host_observation": {"event": "HostProcessExit"},
    }))

    result = run_recovery_feasibility(
        process=process,
        observe=lambda: {"active_action": {"stage": "architect"},
                         "recovery_cutpoint": selected},
        expected_build_id="test-build", expected_platform="claude-code",
        project_root=tmp_path, adapter_output=tmp_path / "host.jsonl",
        observation_timeout=0.1, poll_interval=0.01,
    )

    assert result["status"] == "stop_confirmed"
    assert process.signals == [signal.SIGTERM]
