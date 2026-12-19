"""Codex rollout 主/子会话的增量用量采集。"""

from __future__ import annotations

import json
from pathlib import Path

from auto_engineering.metrics.transcript_parser import CodexSessionTranscriptParser


def _append(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(payload) + "\n")


def _meta(
    *, thread_id: str, cwd: Path, parent_thread_id: str | None = None
) -> dict:
    payload: dict[str, object] = {
        "session_id": thread_id,
        "cwd": str(cwd),
        "thread_source": "subagent" if parent_thread_id else "user",
    }
    if parent_thread_id:
        payload["parent_thread_id"] = parent_thread_id
    return {"type": "session_meta", "payload": payload}


def _usage(input_tokens: int, cached: int, output: int) -> dict:
    return {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {
                    "input_tokens": input_tokens,
                    "cached_input_tokens": cached,
                    "cache_write_input_tokens": 0,
                    "output_tokens": output,
                }
            },
        },
    }


def test_codex_parser_aggregates_parent_and_children_and_ignores_unrelated(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    sessions = tmp_path / "sessions" / "2026" / "08" / "21"
    parent_id = "parent-thread"
    parent = sessions / f"rollout-{parent_id}.jsonl"
    child = sessions / "rollout-child.jsonl"
    unrelated = sessions / "rollout-unrelated.jsonl"
    _append(parent, _meta(thread_id=parent_id, cwd=project))
    _append(parent, {"type": "turn_context", "payload": {"model": "gpt-test"}})
    _append(parent, _usage(1000, 800, 100))
    _append(child, _meta(
        thread_id=parent_id, cwd=project, parent_thread_id=parent_id
    ))
    _append(child, _usage(500, 400, 50))
    _append(unrelated, _meta(
        thread_id="other", cwd=project, parent_thread_id="other"
    ))
    _append(unrelated, _usage(9999, 0, 9999))

    parser = CodexSessionTranscriptParser(
        project, thread_id=parent_id, sessions_root=tmp_path / "sessions"
    )

    result = parser.collect()

    assert result["input_tokens"] == 300
    assert result["cache_read_tokens"] == 1200
    assert result["output_tokens"] == 150
    assert result["model"] == "gpt-test"
    assert result["message_count"] == 2
    assert all(
        context["cumulative_snapshot"] is True
        for context in result["host_contexts"]
    )


def test_codex_usage_follows_app_home_unless_explicit(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "app"
    monkeypatch.setenv("CODEX_HOME", str(home))
    path = home / "sessions" / "rollout-parent.jsonl"
    _append(path, _meta(thread_id="parent", cwd=tmp_path.resolve()))
    _append(path, _usage(100, 20, 10))
    assert CodexSessionTranscriptParser(tmp_path, thread_id="parent").collect()["input_tokens"] == 80
    explicit = CodexSessionTranscriptParser(tmp_path, thread_id="parent", sessions_root=tmp_path / "other")
    assert explicit.collect()["input_tokens"] == 0


def test_codex_parser_is_defined_in_its_host_specific_module() -> None:
    assert CodexSessionTranscriptParser.__module__ == (
        "auto_engineering.metrics.codex_transcript_parser"
    )


def test_codex_parser_keeps_first_snapshot_pending_until_usage_is_read(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    sessions = tmp_path / "sessions"
    parser = CodexSessionTranscriptParser(
        project, thread_id="parent-thread", sessions_root=sessions
    )

    assert parser.collect()["host_contexts"] == []
    transcript = sessions / "2026" / "08" / "21" / "rollout-parent-thread.jsonl"
    _append(transcript, _meta(thread_id="parent-thread", cwd=project))
    _append(transcript, _usage(100, 20, 10))

    result = parser.collect()

    assert result["input_tokens"] == 80
    assert result["host_contexts"][0]["cumulative_snapshot"] is True


def test_codex_parser_marks_late_read_child_as_its_own_snapshot(
    tmp_path: Path, monkeypatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    sessions = tmp_path / "sessions" / "2026" / "08" / "21"
    parent = sessions / "rollout-parent-thread.jsonl"
    child = sessions / "rollout-child.jsonl"
    _append(parent, _meta(thread_id="parent-thread", cwd=project))
    _append(parent, _usage(100, 20, 10))
    _append(child, _meta(
        thread_id="parent-thread", cwd=project, parent_thread_id="parent-thread"
    ))
    _append(child, _usage(80, 10, 5))
    parser = CodexSessionTranscriptParser(
        project, thread_id="parent-thread", sessions_root=tmp_path / "sessions"
    )
    original_read = CodexSessionTranscriptParser._read_cumulative
    child_readable = False

    def flaky_read(path: Path):
        if path == child and not child_readable:
            return (0, 0, 0, 0), "", False, 0
        return original_read(path)

    monkeypatch.setattr(
        CodexSessionTranscriptParser, "_read_cumulative", staticmethod(flaky_read)
    )
    first = parser.collect()
    assert first["host_contexts"][0]["cumulative_snapshot"] is True

    child_readable = True
    second = parser.collect()

    child_context = next(
        context for context in second["host_contexts"]
        if context["host_context_id"].endswith(":rollout-child")
    )
    assert child_context["cumulative_snapshot"] is True


def test_codex_parser_reports_only_positive_cumulative_delta(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    sessions = tmp_path / "sessions" / "2026" / "08" / "21"
    thread_id = "parent-thread"
    parent = sessions / f"rollout-{thread_id}.jsonl"
    _append(parent, _meta(thread_id=thread_id, cwd=project))
    _append(parent, _usage(1000, 800, 100))
    parser = CodexSessionTranscriptParser(
        project, thread_id=thread_id, sessions_root=tmp_path / "sessions"
    )
    first = parser.collect()
    assert first["input_tokens"] == 200
    assert first["host_contexts"][0]["cumulative_snapshot"] is True

    _append(parent, _usage(1400, 1100, 140))
    second = parser.collect()

    assert second["input_tokens"] == 100
    assert second["cache_read_tokens"] == 300
    assert second["output_tokens"] == 40
    assert "cumulative_snapshot" not in second["host_contexts"][0]
    assert parser.collect()["input_tokens"] == 0

    restarted = CodexSessionTranscriptParser(
        project, thread_id=thread_id, sessions_root=tmp_path / "sessions"
    )
    replayed = restarted.collect()
    assert replayed["input_tokens"] == 300
    assert replayed["output_tokens"] == 140
    assert replayed["host_contexts"][0]["cumulative_snapshot"] is True


def test_codex_parser_keeps_new_round_trip_when_cumulative_usage_is_unchanged(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    thread_id = "parent-thread"
    parent = tmp_path / "sessions" / f"rollout-{thread_id}.jsonl"
    _append(parent, _meta(thread_id=thread_id, cwd=project))
    usage = _usage(1000, 800, 100)
    _append(parent, usage)
    parser = CodexSessionTranscriptParser(
        project, thread_id=thread_id, sessions_root=tmp_path / "sessions"
    )

    parser.collect()
    _append(parent, usage)
    result = parser.collect()

    assert result["host_contexts"] == [{
        "host_context_id": f"openai:{parent.stem}",
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 0,
        "model": "unknown",
        "round_trips": 1,
        "usage_source": "codex-rollout",
        "provider": "openai",
    }]


def test_codex_parser_rejects_missing_or_malformed_session_facts(
    tmp_path: Path, monkeypatch
) -> None:
    parser = CodexSessionTranscriptParser(
        tmp_path / "project", thread_id="thread-missing",
        sessions_root=tmp_path / "sessions",
    )
    assert parser.collect()["message_count"] == 0
    assert parser._same_project(None) is False
    assert parser._same_project("") is False
    assert parser._find_main_file() is None
    assert parser._read_meta(tmp_path / "bad.jsonl") == {}
    assert parser._read_cumulative(tmp_path / "bad.jsonl")[2] is False
    parser.reset()
    assert parser._main_file is None


def test_codex_parser_skips_malformed_and_non_usage_lines(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    path = tmp_path / "rollout.jsonl"
    path.write_text(
        "{bad-json}\n"
        + json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {}}})
        + "\n",
        encoding="utf-8",
    )
    parser = CodexSessionTranscriptParser(
        project, thread_id="thread", sessions_root=tmp_path
    )
    assert parser._read_cumulative(path) == ((0, 0, 0, 0), "", False, 0)


def test_codex_parser_skips_valid_json_values_that_are_not_objects(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    metadata_path = tmp_path / "metadata.jsonl"
    metadata_path.write_text(
        '"not-an-event"\n'
        + json.dumps(_meta(thread_id="thread", cwd=project))
        + "\n",
        encoding="utf-8",
    )
    usage_path = tmp_path / "usage.jsonl"
    usage_path.write_text(
        "[]\n"
        + json.dumps({"type": "event_msg", "payload": "not-an-object"})
        + "\n"
        + json.dumps({
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"total_token_usage": {"input_tokens": "invalid"}},
            },
        })
        + "\n"
        + json.dumps(_usage(100, 20, 10))
        + "\n",
        encoding="utf-8",
    )

    assert CodexSessionTranscriptParser._read_meta(metadata_path) == _meta(
        thread_id="thread", cwd=project
    )["payload"]
    assert CodexSessionTranscriptParser._read_cumulative(usage_path) == (
        (80, 20, 0, 10), "", True, 1
    )
