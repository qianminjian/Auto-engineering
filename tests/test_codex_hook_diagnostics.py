"""回调诊断不输出宿主原文，也不跟随项目外链接。"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name != "posix", reason="私有诊断文件只支持 POSIX 权限")
def test_diagnostic_opt_in_redaction_and_boundary(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    trace = root / ".ae-codex-diagnostic.jsonl"

    def run() -> None:
        result = subprocess.run(
            [sys.executable, "-ISB", str(Path(__file__).parents[1] / "hooks/scope.py"), "codex"],
            input=json.dumps({
                "cwd": str(root), "session_id": "private-session",
                "tool_name": "private-tool", "hook_event_name": "PostToolUse",
                "tool_input": {"message": "private-input"},
                "tool_response": {"task_name": "private-output"},
            }),
            capture_output=True, text=True, check=True,
        )
        assert result.stdout == result.stderr == ""

    run()
    assert not trace.exists()
    trace.touch(mode=0o600)
    run()
    record = json.loads(trace.read_text())
    assert record["tool"] == "other" and record["output"] == ["task_name"]
    assert record["binding"] == "no_lease"
    assert "private" not in trace.read_text() and str(root) not in trace.read_text()
    outside = trace.rename(tmp_path / "outside")
    expected = outside.read_bytes()
    trace.symlink_to(outside)
    run()
    trace.unlink()
    os.link(outside, trace)
    run()
    assert outside.read_bytes() == expected
    trace.unlink()
    trace.touch(mode=0o600)
    trace.write_bytes(b"x" * 65536)
    run()
    assert trace.stat().st_size == 65536
