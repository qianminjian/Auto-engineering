"""两个独立 SQLite 写连接竞争同一 EventStore 序号时必须原子失败。"""

from __future__ import annotations

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from auto_engineering.engine.state import EngineState
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType
from tests.subprocess_env import build_test_subprocess_env


def test_competing_writers_leave_one_replayable_tick(tmp_path) -> None:
    thread_id = "thread-competing-writers"
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-competing-writers",
        "thread_id": thread_id,
        "tick": 0,
        "stage": "architect",
        "correlation_id": thread_id,
        "extensions": {},
        "action": "architect",
    }
    state = EngineState(
        thread_id=thread_id,
        requirement="并发 Tick 原子性",
        current_stage="architect",
    )
    database = tmp_path / "events.db"
    with SQLiteEventStore(database) as seed:
        seed.commit_tick(
            events=[
                LoopEvent.create(
                    thread_id=thread_id,
                    sequence=0,
                    event_type=LoopEventType.LOOP_INITIALIZED,
                    payload={"state": state.to_dict()},
                    correlation_id=thread_id,
                ),
                LoopEvent.create(
                    thread_id=thread_id,
                    sequence=1,
                    event_type=LoopEventType.ACTION_ISSUED,
                    payload={"action": action},
                    correlation_id=thread_id,
                ),
            ],
            state=state,
            action=action,
        )

    writers = [SQLiteEventStore(database), SQLiteEventStore(database)]
    barrier = Barrier(2)
    originals = [writer._load_stream_unlocked for writer in writers]
    for writer, original in zip(writers, originals, strict=True):
        def load_then_race(thread: str, *, load=original):
            stream = load(thread)
            barrier.wait(timeout=5)
            return stream

        writer._load_stream_unlocked = load_then_race

    def compete(index: int) -> str:
        rejection = LoopEvent.create(
            thread_id=thread_id,
            sequence=2,
            event_type=LoopEventType.RESULT_REJECTION_RECORDED,
            payload={
                "action_message_id": action["message_id"],
                "candidate_sha256": str(index + 1) * 64,
                "candidate_result_message_id": f"rejected-{index}",
                "error_code": "ARCHITECT_PLAN_INVALID",
                "violations": [],
                "rejection_source": "core_result",
            },
            correlation_id=thread_id,
            causation_id=action["message_id"],
        )
        try:
            writers[index].commit_tick(
                events=[rejection], state=state, action=action
            )
            return "committed"
        except ValueError as exc:
            assert "事件 sequence 必须严格连续" in str(exc)
            return "rejected"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(compete, index) for index in range(2)]
            assert sorted(result.result(timeout=10) for result in results) == [
                "committed",
                "rejected",
            ]
        for writer, original in zip(writers, originals, strict=True):
            writer._load_stream_unlocked = original
        recovered_state, recovered_action = writers[0].load_recovery_bundle(thread_id)
        stream = writers[0].load_stream(thread_id)
        assert recovered_state.to_dict() == state.to_dict()
        assert recovered_action == action
        assert [event.sequence for event in stream] == [0, 1, 2]
        assert sum(
            event.event_type is LoopEventType.RESULT_REJECTION_RECORDED
            for event in stream
        ) == 1
    finally:
        for writer, original in zip(writers, originals, strict=True):
            writer._load_stream_unlocked = original
            writer.close()


def test_process_killed_during_tick_leaves_previous_event_store_state(
    tmp_path,
) -> None:
    """SQLite 重开后必须丢弃进程硬退出时尚未提交的整笔 Tick。"""

    database = tmp_path / "crash-recovery.db"
    ready = tmp_path / "transaction-open"
    child_code = """
import sys
import time
from pathlib import Path
from auto_engineering.engine.state import EngineState
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType

thread_id = "thread-killed-transaction"
state = EngineState(
    thread_id=thread_id,
    requirement="EventStore 进程硬退出原子性",
    current_stage="architect",
)
action = {
    "schema_version": "1.1",
    "message_type": "action",
    "message_id": "action-killed-transaction",
    "thread_id": thread_id,
    "tick": 0,
    "stage": "architect",
    "correlation_id": thread_id,
    "extensions": {},
    "action": "architect",
}

def pause_after_action(point):
    if point == "after_action":
        Path(sys.argv[2]).write_text("transaction is open", encoding="utf-8")
        while True:
            time.sleep(1)

store = SQLiteEventStore(sys.argv[1], fault_injector=pause_after_action)
store.commit_tick(
    events=[
        LoopEvent.create(
            thread_id=thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=thread_id,
        ),
        LoopEvent.create(
            thread_id=thread_id,
            sequence=1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": action},
            correlation_id=thread_id,
        ),
    ],
    state=state,
    action=action,
)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", child_code, str(database), str(ready)],
        cwd=tmp_path,
        env=build_test_subprocess_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and process.poll() is None:
            if time.monotonic() >= deadline:
                raise AssertionError("子进程未进入未提交事务")
            time.sleep(0.01)
        assert ready.is_file()
        process.kill()
        process.communicate(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)

    with SQLiteEventStore(database) as recovered:
        thread_id = "thread-killed-transaction"
        assert recovered.load_stream(thread_id) == []
        assert recovered.load_projection(thread_id) is None
        assert recovered.load_action_snapshot(thread_id) is None
