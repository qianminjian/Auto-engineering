"""重新初始化在独立进程硬退出后的公开恢复链。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from auto_engineering.cli.dev_loop import run_tick_resume, run_tick_status
from auto_engineering.cli.status import _collect_status_json
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEventType
from tests.test_reinitialize_trajectory import _result, _seed

_CHILD_CODE = """
import os
import sys
from pathlib import Path

from auto_engineering.cli.dev_loop import _process_state_reconciliation_result
from auto_engineering.loop.event_store import SQLiteEventStore

root = Path(sys.argv[1])
events = SQLiteEventStore(root / ".ae-state" / "events.db")

def hard_exit(*args, **kwargs):
    os._exit(23)

if sys.argv[2] == "after_selection":
    from auto_engineering.loop import design_ledger_reinitialization
    design_ledger_reinitialization.reinitialize_design_intake = hard_exit
else:
    events.replace_protocol_result_response = hard_exit

_process_state_reconciliation_result(
    result_file=root / "result.json", root=root, events=events,
)
"""


@pytest.mark.parametrize("exit_point", ["after_selection", "after_new_action"])
def test_hard_exit_reinitialize_resumes_without_duplicate_thread(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    exit_point: str,
) -> None:
    design = tmp_path / "design" / "current.md"
    design.parent.mkdir()
    design.write_text("## B1. 页面\n### B1.1 容器\n#### 初始化页面\n", encoding="utf-8")
    state_dir = tmp_path / ".ae-state"
    state_dir.mkdir()
    event_db = state_dir / "events.db"
    events, _, gate = _seed(tmp_path, event_db)
    (tmp_path / "result.json").write_text(
        json.dumps(_result(gate)), encoding="utf-8",
    )
    events.close()

    child = subprocess.run(
        [sys.executable, "-c", _CHILD_CODE, str(tmp_path), exit_point],
        cwd=Path(__file__).parents[1],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert child.returncode == 23, child.stderr

    with SQLiteEventStore(event_db) as reopened:
        old_state = reopened.load_projection("thread-old")
        assert old_state is not None and old_state.state_reconciliation is not None
        target_id = old_state.state_reconciliation["new_thread_id"]
        assert reopened.load_protocol_result("thread-old", gate["message_id"])[1]["thread_id"] == "thread-old"
    run_tick_status(tmp_path)
    pending = json.loads(capsys.readouterr().out)
    assert pending["next_operation"]["argv"] == ["dev-loop", "--resume", "thread-old"]
    assert _collect_status_json(tmp_path)["next_operation"] == pending["next_operation"]

    run_tick_resume("thread-old", tmp_path)
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["thread_id"] == target_id
    with SQLiteEventStore(event_db) as reopened:
        assert set(reopened.thread_ids()) == {"thread-old", target_id}
        replay = reopened.load_protocol_result("thread-old", gate["message_id"])
        assert replay is not None and replay[1]["thread_id"] == target_id
        assert sum(
            event.event_type is LoopEventType.PROTOCOL_RESULT_RESPONSE_REBOUND
            for event in reopened.load_stream("thread-old")
        ) == 1
