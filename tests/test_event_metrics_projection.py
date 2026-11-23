"""Phase 83 T466：指标必须来自 EventStore 重放事实。"""

import json

from auto_engineering.config.runtime_config import RuntimeConfig
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType
from auto_engineering.loop.tick_orchestrator import TickOrchestrator
from auto_engineering.metrics.codex_transcript_parser import CodexSessionTranscriptParser
from auto_engineering.metrics.collector import MetricsCollector
from auto_engineering.metrics.event_projection import (
    project_event_metrics,
    project_metrics_events,
    usage_records_from_events,
)
from auto_engineering.metrics.usage import UsageRecord


def _event(sequence: int, event_type: LoopEventType, changes: dict) -> LoopEvent:
    return LoopEvent.create(
        thread_id="thread-1",
        sequence=sequence,
        event_type=event_type,
        payload={"changes": changes},
        correlation_id="thread-1",
    )


def test_replay_projects_major_and_refine_counts_instead_of_zero() -> None:
    events = [
        _event(1, LoopEventType.CRITIC_STATE_UPDATED, {"total_majors": 1}),
        _event(2, LoopEventType.PLAN_STATE_UPDATED, {"plan_refine_count": 1}),
        _event(3, LoopEventType.CRITIC_STATE_UPDATED, {"total_majors": 2}),
        _event(4, LoopEventType.PLAN_STATE_UPDATED, {"plan_refine_count": 2}),
    ]

    summary = project_event_metrics(events)

    assert summary["total_majors"] == 2
    assert summary["plan_refine_count"] == 2


def test_tick_projection_uses_recorded_duration_and_marks_legacy_duration_missing() -> None:
    telemetry = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.TELEMETRY_RECORDED,
        payload={
            "changes": {
                "action_history": [{"tick": 1, "t_total_ms": 1234.56}],
            }
        },
        correlation_id="thread-1",
    )
    action = LoopEvent.create(
        thread_id="thread-1",
        sequence=1,
        event_type=LoopEventType.ACTION_ISSUED,
        payload={
            "action": {
                "action": "do",
                "stage": "architect",
                "tick": 1,
            }
        },
        correlation_id="thread-1",
    )
    legacy_action = LoopEvent.create(
        thread_id="thread-2",
        sequence=0,
        event_type=LoopEventType.ACTION_ISSUED,
        payload={
            "action": {
                "action": "do",
                "stage": "architect",
                "tick": 1,
            }
        },
        correlation_id="thread-2",
    )

    projected = project_metrics_events([telemetry, action, legacy_action])
    measured_tick, unavailable_tick = (
        event for event in projected if event["event_type"] == "tick_complete"
    )

    assert measured_tick["payload"]["duration_ms"] == 1235
    assert measured_tick["payload"]["duration_source"] == "recorded"
    assert unavailable_tick["payload"]["duration_ms"] is None
    assert unavailable_tick["payload"]["duration_source"] == "unavailable"


def test_unknown_usage_is_explicitly_measurement_incomplete() -> None:
    record = UsageRecord(
        thread_id="thread-1", session_id="session-1", tick=1,
        stage="architect", worker="architect-0", input_units=None,
        cache_read_units=None, cache_write_units=None, output_units=None,
        provider="codex", model="unknown", usage_source="unsupported",
        estimated=False,
    )

    summary = project_event_metrics([], [record])

    assert summary["measurement_incomplete"] is True
    assert summary["usage"]["unknown_records"] == 1


def test_usage_recorded_event_is_the_only_runtime_usage_input(tmp_path) -> None:
    event = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.USAGE_RECORDED,
        payload={
            "usage": {
                "session_id": "session-1",
                "tick": 1,
                "stage": "developer",
                "worker": "main",
                "input_units": 10,
                "cache_read_units": 2,
                "cache_write_units": 1,
                "output_units": 5,
                "provider": "test",
                "model": "test-model",
                "usage_source": "test",
                "estimated": False,
            }
        },
        correlation_id="thread-1",
    )
    with SQLiteEventStore(tmp_path / "events.db") as store:
        store.append([event])
        summary = project_event_metrics(store.load_stream("thread-1"))
        assert summary["usage"] == {
            "input_units": 10,
            "cache_read_units": 2,
            "cache_write_units": 1,
            "output_units": 5,
            "records": 1,
            "unknown_records": 0,
        }


def test_event_store_backed_collector_has_no_local_metric_buffer(tmp_path) -> None:
    event = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.USAGE_RECORDED,
        payload={"usage": {"input_units": 7, "output_units": 3}},
        correlation_id="thread-1",
    )
    with SQLiteEventStore(tmp_path / "events.db") as store:
        store.append([event])
        collector = MetricsCollector(tmp_path, event_store=store)
        collector.begin_requirement("thread-1", "hash")
        summary = collector._compute_summary()
        assert summary["M5_token_efficiency"]["total_input_tokens"] == 7
        assert summary["M5_token_efficiency"]["total_output_tokens"] == 3


def test_usage_projection_preserves_host_contexts_and_round_trips() -> None:
    event = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.USAGE_RECORDED,
        payload={"usage": {
            "session_id": "session-1",
            "tick": 1,
            "stage": "architect",
            "worker": "main",
            "input_units": 30,
            "cache_read_units": 0,
            "cache_write_units": 0,
            "output_units": 6,
            "provider": "test",
            "usage_source": "test",
            "estimated": False,
            "action_message_id": "action-1",
            "host_contexts": [
                {
                    "host_context_id": "provider:main",
                    "input_tokens": 10,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 2,
                    "model": "test-model",
                    "round_trips": 2,
                },
                {
                    "host_context_id": "provider:worker",
                    "input_tokens": 20,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 4,
                    "model": "test-model",
                    "round_trips": 1,
                },
            ],
        }},
        correlation_id="thread-1",
    )

    records = usage_records_from_events([event])

    assert {record.host_context_id for record in records} == {
        "provider:main", "provider:worker",
    }
    assert sum(record.input_units or 0 for record in records) == 30
    assert sum(record.round_trips or 0 for record in records) == 3


def test_tick_persists_per_context_usage_on_the_event_store_fact(tmp_path) -> None:
    class UsageCollector:
        def collect(self) -> dict[str, object]:
            return {
                "input_tokens": 30,
                "output_tokens": 6,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "provider": "test",
                "usage_source": "test",
                "host_contexts": [{
                    "host_context_id": "test:main",
                    "input_tokens": 30,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 6,
                    "model": "test-model",
                    "round_trips": 3,
                }],
            }

    orchestrator = TickOrchestrator(
        project_root=tmp_path,
        runtime_config=RuntimeConfig(environ={"AE_TOKEN_TRACKING": "1"}),
        usage_collector=UsageCollector(),
    )
    orchestrator.init("核验单一 context usage 事实")

    orchestrator._collect_token_usage()

    usage = orchestrator._pending_domain_events[-1].payload["usage"]
    assert usage["host_contexts"] == ({
        "host_context_id": "test:main",
        "input_tokens": 30,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 6,
        "model": "test-model",
        "round_trips": 3,
    },)


def test_restarted_collector_records_only_usage_not_already_in_event_store(
    tmp_path,
) -> None:
    class CumulativeUsageCollector:
        def collect(self) -> dict[str, object]:
            return {
                "input_tokens": 45,
                "output_tokens": 9,
                "cache_read_tokens": 15,
                "cache_write_tokens": 0,
                "provider": "test",
                "usage_source": "test-transcript",
                "host_contexts": [{
                    "host_context_id": "test:session",
                    "input_tokens": 45,
                    "cache_read_tokens": 15,
                    "cache_write_tokens": 0,
                    "output_tokens": 9,
                    "model": "test-model",
                    "round_trips": 3,
                    "cumulative_snapshot": True,
                }, {
                    "host_context_id": "test:new-session",
                    "input_tokens": 8,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 1,
                    "model": "test-model",
                    "round_trips": 1,
                }],
            }

    previous = LoopEvent.create(
        thread_id="usage-thread",
        sequence=0,
        event_type=LoopEventType.USAGE_RECORDED,
        payload={"usage": {
            "session_id": "usage-thread",
            "tick": 1,
            "stage": "architect",
            "worker": "architect",
            "provider": "test",
            "usage_source": "test-transcript",
            "input_units": 30,
            "cache_read_units": 10,
            "cache_write_units": 0,
            "output_units": 6,
            "host_contexts": [{
                "host_context_id": "test:session",
                "input_tokens": 30,
                "cache_read_tokens": 10,
                "cache_write_tokens": 0,
                "output_tokens": 6,
                "model": "test-model",
                "round_trips": 2,
            }],
        }},
        correlation_id="usage-thread",
    )

    class EventStoreView:
        def load_stream(self, thread_id: str) -> list[LoopEvent]:
            assert thread_id == "usage-thread"
            return [previous]

    orchestrator = TickOrchestrator(
        project_root=tmp_path,
        runtime_config=RuntimeConfig(environ={"AE_TOKEN_TRACKING": "1"}),
        usage_collector=CumulativeUsageCollector(),
    )
    orchestrator.init("重启后不重复记录历史用量")
    orchestrator._state.thread_id = "usage-thread"
    orchestrator._event_store = EventStoreView()

    orchestrator._collect_token_usage()

    usage = orchestrator._pending_domain_events[-1].payload["usage"]
    assert usage["input_units"] == 23
    assert usage["cache_read_units"] == 5
    assert usage["output_units"] == 4
    assert usage["host_contexts"] == ({
        "host_context_id": "test:session",
        "input_tokens": 15,
        "cache_read_tokens": 5,
        "cache_write_tokens": 0,
        "output_tokens": 3,
        "model": "test-model",
        "round_trips": 1,
    }, {
        "host_context_id": "test:new-session",
        "input_tokens": 8,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 1,
        "model": "test-model",
        "round_trips": 1,
    },)


def test_tick_records_usage_when_only_cache_tokens_are_nonzero(tmp_path) -> None:
    class UsageCollector:
        def collect(self) -> dict[str, object]:
            return {
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 12,
                "cache_write_tokens": 3,
                "provider": "test",
                "usage_source": "test",
                "host_contexts": [{
                    "host_context_id": "test:main",
                    "input_tokens": 0,
                    "cache_read_tokens": 12,
                    "cache_write_tokens": 3,
                    "output_tokens": 0,
                    "model": "test-model",
                    "round_trips": 1,
                }],
            }

    orchestrator = TickOrchestrator(
        project_root=tmp_path,
        runtime_config=RuntimeConfig(environ={"AE_TOKEN_TRACKING": "1"}),
        usage_collector=UsageCollector(),
    )
    orchestrator.init("核验纯缓存用量也会进入事实账本")

    orchestrator._collect_token_usage()

    assert orchestrator._pending_domain_events
    assert orchestrator._pending_domain_events[-1].event_type is LoopEventType.USAGE_RECORDED
    usage = orchestrator._pending_domain_events[-1].payload["usage"]
    assert usage["cache_read_units"] == 12
    assert usage["cache_write_units"] == 3


def test_zero_token_codex_round_trip_becomes_event_store_usage_fact(tmp_path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    thread_id = "thread-zero-delta"
    transcript = tmp_path / "sessions" / f"rollout-{thread_id}.jsonl"
    transcript.parent.mkdir(parents=True)
    metadata = {
        "type": "session_meta",
        "payload": {
            "session_id": thread_id,
            "cwd": str(project),
            "thread_source": "user",
        },
    }
    token_count = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {
                    "input_tokens": 100,
                    "cached_input_tokens": 80,
                    "cache_write_input_tokens": 0,
                    "output_tokens": 20,
                }
            },
        },
    }
    transcript.write_text(
        json.dumps(metadata) + "\n" + json.dumps(token_count) + "\n",
        encoding="utf-8",
    )
    parser = CodexSessionTranscriptParser(
        project, thread_id=thread_id, sessions_root=transcript.parent
    )
    parser.collect()
    with transcript.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(token_count) + "\n")

    orchestrator = TickOrchestrator(
        project_root=project,
        runtime_config=RuntimeConfig(environ={"AE_TOKEN_TRACKING": "1"}),
        usage_collector=parser,
    )
    orchestrator.init("核验零 token 增量往返仍进入用量事实")

    orchestrator._collect_token_usage()

    event = orchestrator._pending_domain_events[-1]
    assert event.event_type is LoopEventType.USAGE_RECORDED
    usage = event.payload["usage"]
    assert usage["input_units"] == 0
    assert usage["output_units"] == 0
    assert usage["host_contexts"] == ({
        "host_context_id": f"openai:{transcript.stem}",
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 0,
        "model": "unknown",
        "round_trips": 1,
        "usage_source": "codex-rollout",
        "provider": "openai",
    },)
