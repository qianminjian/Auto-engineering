"""T110d: SessionTranscriptParser 单元测试.

Covers: encode_cwd, collect (empty/incremental/dedup/subagent), reset, create_parser gating.
"""

import json
from pathlib import Path

from auto_engineering.metrics.transcript_parser import (
    CodexSessionTranscriptParser,
    SessionTranscriptParser,
    _encode_cwd,
    create_parser,
)


def test_claude_usage_follows_config_directory(tmp_path, monkeypatch):
    config = tmp_path / "app"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    transcript = config / "projects" / _encode_cwd(str(tmp_path.resolve())) / "session.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({
        "type": "assistant",
        "message": {"id": "response", "usage": {"input_tokens": 31, "output_tokens": 4}},
    }) + "\n")
    assert SessionTranscriptParser(tmp_path).collect()["input_tokens"] == 31


class TestEncodeCwd:
    def test_encode_simple_path(self):
        result = _encode_cwd("/Users/test/project")
        assert result == "-Users-test-project"

    def test_encode_no_leading_slash(self):
        result = _encode_cwd("home/user/project")
        assert result == "home-user-project"

    def test_encode_single_dir(self):
        result = _encode_cwd("/tmp")
        assert result == "-tmp"

    def test_encode_matches_claude_for_dots_underscores_and_spaces(self):
        result = _encode_cwd("/private/tmp/demo.build/voice_clone app")
        assert result == "-private-tmp-demo-build-voice-clone-app"


class TestSessionTranscriptParserCollect:
    """Tests for collect() with various JSONL scenarios."""

    def test_collect_empty_when_no_session_dir(self, tmp_path):
        parser = SessionTranscriptParser(tmp_path / "nonexistent")
        result = parser.collect()
        assert result["input_tokens"] == 0
        assert result["output_tokens"] == 0
        assert result["model"] == "unknown"
        assert result["message_count"] == 0
        assert result["source"] == "transcript"

    def test_first_snapshot_stays_pending_until_session_is_read(
        self, tmp_path, monkeypatch,
    ):
        import auto_engineering.metrics.transcript_parser as transcript_parser

        projects_root = tmp_path / "claude-projects"
        monkeypatch.setattr(transcript_parser, "_CC_PROJECTS_DIR", projects_root)
        parser = SessionTranscriptParser(tmp_path)

        assert parser.collect()["host_contexts"] == []
        session_file = projects_root / _encode_cwd(str(tmp_path)) / "session.jsonl"
        session_file.parent.mkdir(parents=True)
        session_file.write_text(json.dumps({
            "type": "assistant",
            "message": {
                "id": "message-1",
                "model": "claude-test",
                "usage": {"input_tokens": 20, "output_tokens": 5},
            },
        }) + "\n")

        result = parser.collect()

        assert result["input_tokens"] == 20
        assert result["host_contexts"][0]["cumulative_snapshot"] is True

    def test_late_read_subagent_gets_its_own_cumulative_snapshot(
        self, tmp_path, monkeypatch,
    ):
        import auto_engineering.metrics.transcript_parser as transcript_parser

        projects_root = tmp_path / "claude-projects"
        monkeypatch.setattr(transcript_parser, "_CC_PROJECTS_DIR", projects_root)
        session_dir = projects_root / _encode_cwd(str(tmp_path))
        session_file = session_dir / "session-one.jsonl"
        child_file = session_dir / "session-one" / "subagents" / "agent-42.jsonl"

        def assistant(message_id: str, input_tokens: int) -> dict:
            return {"type": "assistant", "message": {
                "id": message_id,
                "model": "claude-test",
                "usage": {"input_tokens": input_tokens, "output_tokens": 5},
            }}

        session_file.parent.mkdir(parents=True)
        session_file.write_text(json.dumps(assistant("main-1", 30)) + "\n")
        child_file.parent.mkdir(parents=True)
        child_file.write_text(json.dumps(assistant("worker-1", 20)) + "\n")
        parser = SessionTranscriptParser(tmp_path)
        original_read = SessionTranscriptParser._read_incremental
        child_readable = False

        def flaky_read(self, filepath: Path, offset: int):
            if filepath == child_file and not child_readable:
                raise OSError("temporary child transcript read failure")
            return original_read(self, filepath, offset)

        monkeypatch.setattr(SessionTranscriptParser, "_read_incremental", flaky_read)

        first = parser.collect()
        assert first["host_contexts"][0]["cumulative_snapshot"] is True
        assert len(first["host_contexts"]) == 1

        child_readable = True
        second = parser.collect()

        child_context = next(
            context for context in second["host_contexts"]
            if context["host_context_id"].endswith(":agent-42")
        )
        assert child_context["cumulative_snapshot"] is True

    def test_collect_empty_when_no_jsonl_files(self, tmp_path, monkeypatch):
        """Session dir exists but has no .jsonl files."""
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        session_dir.mkdir(parents=True, exist_ok=True)

        parser = SessionTranscriptParser(tmp_path)
        result = parser.collect()
        assert result["input_tokens"] == 0
        assert result["message_count"] == 0

    def test_collect_parses_assistant_with_usage(self, tmp_path, monkeypatch):
        """Parse assistant lines with usage blocks."""
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        session_dir.mkdir(parents=True, exist_ok=True)

        jsonl_content = json.dumps({
            "type": "assistant",
            "message": {
                "id": "msg_001",
                "model": "claude-sonnet-4-6",
                "usage": {"input_tokens": 500, "output_tokens": 200},
            },
        }) + "\n"

        jsonl_file = session_dir / "session.jsonl"
        jsonl_file.write_text(jsonl_content)

        def fake_find(self):
            return jsonl_file
        monkeypatch.setattr(
            SessionTranscriptParser, "_find_latest_session", fake_find)

        parser = SessionTranscriptParser(tmp_path)
        result = parser.collect()
        assert result["input_tokens"] == 500
        assert result["output_tokens"] == 200
        assert "claude-sonnet-4-6" in result["model"]
        assert result["message_count"] == 1
        assert result["host_contexts"][0]["cumulative_snapshot"] is True

        restarted = SessionTranscriptParser(tmp_path)
        monkeypatch.setattr(
            SessionTranscriptParser, "_find_latest_session", fake_find)
        replayed = restarted.collect()
        assert replayed["input_tokens"] == 500
        assert replayed["host_contexts"][0]["cumulative_snapshot"] is True

    def test_collect_preserves_cache_read_and_write_usage(self, tmp_path, monkeypatch):
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        session_dir.mkdir(parents=True, exist_ok=True)
        jsonl_file = session_dir / "cache-session.jsonl"
        jsonl_file.write_text(json.dumps({
            "type": "assistant",
            "message": {
                "id": "cache-1",
                "model": "claude",
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "cache_read_input_tokens": 300,
                    "cache_creation_input_tokens": 40,
                },
            },
        }) + "\n")
        monkeypatch.setattr(
            SessionTranscriptParser,
            "_find_latest_session",
            lambda self: jsonl_file,
        )

        result = SessionTranscriptParser(tmp_path).collect()

        assert result["cache_read_tokens"] == 300
        assert result["cache_write_tokens"] == 40

    def test_collect_skips_non_assistant(self, tmp_path, monkeypatch):
        """Only type=='assistant' lines are parsed."""
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        session_dir.mkdir(parents=True, exist_ok=True)

        lines = [
            {"type": "system", "message": {"id": "s1", "usage": {"input_tokens": 10}}},
            {"type": "user", "message": {"id": "u1", "usage": {"input_tokens": 20}}},
            {"type": "assistant", "message": {"id": "a1", "model": "claude", "usage": {"input_tokens": 30, "output_tokens": 10}}},  # noqa: E501
        ]
        jsonl_file = session_dir / "session.jsonl"
        jsonl_file.write_text("\n".join(json.dumps(l) for l in lines) + "\n")  # noqa: E741

        def fake_find(self):
            return jsonl_file
        monkeypatch.setattr(
            SessionTranscriptParser, "_find_latest_session", fake_find)

        parser = SessionTranscriptParser(tmp_path)
        result = parser.collect()
        assert result["input_tokens"] == 30
        assert result["output_tokens"] == 10
        assert result["message_count"] == 1

    def test_collect_deduplicates_by_message_id(self, tmp_path, monkeypatch):
        """Same message.id across calls is only counted once."""
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        session_dir.mkdir(parents=True, exist_ok=True)

        jsonl_file = session_dir / "session.jsonl"
        jsonl_file.write_text(json.dumps({
            "type": "assistant",
            "message": {
                "id": "msg_001",
                "model": "claude",
                "usage": {"input_tokens": 100, "output_tokens": 50},
            },
        }) + "\n")

        def fake_find(self):
            return jsonl_file
        monkeypatch.setattr(
            SessionTranscriptParser, "_find_latest_session", fake_find)

        parser = SessionTranscriptParser(tmp_path)
        r1 = parser.collect()
        assert r1["input_tokens"] == 100

        # Second call — same file, same msg id, should be deduped
        r2 = parser.collect()
        assert r2["input_tokens"] == 0
        assert r2["message_count"] == 0

    def test_collect_counts_positive_usage_delta_for_streamed_message(
        self, tmp_path, monkeypatch
    ):
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        session_dir.mkdir(parents=True, exist_ok=True)
        jsonl_file = session_dir / "streamed.jsonl"
        records = [
            {
                "type": "assistant",
                "message": {
                    "id": "stream-1",
                    "model": "claude",
                    "usage": {"input_tokens": 100, "output_tokens": 0},
                },
            },
            {
                "type": "assistant",
                "message": {
                    "id": "stream-1",
                    "model": "claude",
                    "usage": {"input_tokens": 100, "output_tokens": 25},
                },
            },
        ]
        jsonl_file.write_text(
            "\n".join(json.dumps(record) for record in records) + "\n"
        )
        monkeypatch.setattr(
            SessionTranscriptParser,
            "_find_latest_session",
            lambda self: jsonl_file,
        )

        result = SessionTranscriptParser(tmp_path).collect()

        assert result["input_tokens"] == 100
        assert result["output_tokens"] == 25
        assert result["message_count"] == 1

    def test_collect_incremental(self, tmp_path, monkeypatch):
        """Second call with new lines reads only new data."""
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        session_dir.mkdir(parents=True, exist_ok=True)

        jsonl_file = session_dir / "session.jsonl"
        initial = json.dumps({
            "type": "assistant",
            "message": {
                "id": "msg_001",
                "model": "claude",
                "usage": {"input_tokens": 100, "output_tokens": 50},
            },
        }) + "\n"
        jsonl_file.write_text(initial)

        def fake_find(self):
            return jsonl_file
        monkeypatch.setattr(
            SessionTranscriptParser, "_find_latest_session", fake_find)

        parser = SessionTranscriptParser(tmp_path)
        r1 = parser.collect()
        assert r1["input_tokens"] == 100

        # Append new line
        new_line = json.dumps({
            "type": "assistant",
            "message": {
                "id": "msg_002",
                "model": "claude",
                "usage": {"input_tokens": 200, "output_tokens": 80},
            },
        }) + "\n"
        with open(jsonl_file, "a") as f:
            f.write(new_line)

        r2 = parser.collect()
        assert r2["input_tokens"] == 200
        assert r2["output_tokens"] == 80
        assert r2["message_count"] == 1

    def test_collect_handles_malformed_jsonl(self, tmp_path, monkeypatch):
        """Malformed JSON lines are silently skipped."""
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        session_dir.mkdir(parents=True, exist_ok=True)

        lines = [
            "not valid json",
            json.dumps({"type": "assistant", "message": {"id": "ok", "model": "x", "usage": {"input_tokens": 5}}}),
            "",
            "{broken",
        ]
        jsonl_file = session_dir / "session.jsonl"
        jsonl_file.write_text("\n".join(lines) + "\n")

        def fake_find(self):
            return jsonl_file
        monkeypatch.setattr(
            SessionTranscriptParser, "_find_latest_session", fake_find)

        parser = SessionTranscriptParser(tmp_path)
        result = parser.collect()
        assert result["input_tokens"] == 5
        assert result["message_count"] == 1

    def test_collect_subagent_files(self, tmp_path, monkeypatch):
        """Subagent agent-*.jsonl files are also read."""
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        main_file = session_dir / "session.jsonl"
        subagent_dir = session_dir / main_file.stem / "subagents"
        subagent_dir.mkdir(parents=True, exist_ok=True)
        main_file.write_text(json.dumps({
            "type": "assistant",
            "message": {
                "id": "main_001",
                "model": "claude-sonnet-4-6",
                "usage": {"input_tokens": 100, "output_tokens": 10},
            },
        }) + "\n")

        agent_file = subagent_dir / "agent-explore.jsonl"
        agent_file.write_text(json.dumps({
            "type": "assistant",
            "message": {
                "id": "sub_001",
                "model": "claude-haiku-4-5",
                "usage": {"input_tokens": 300, "output_tokens": 120},
            },
        }) + "\n")

        class FakeParser(SessionTranscriptParser):
            def _find_latest_session(self):
                return main_file

        parser = FakeParser(tmp_path)
        result = parser.collect()
        assert result["input_tokens"] == 400
        assert result["output_tokens"] == 130
        assert "claude-haiku-4-5" in result["model"]
        assert result["message_count"] == 2
        assert {
            context["host_context_id"] for context in result["host_contexts"]
        } == {"anthropic:session", "anthropic:agent-explore"}
        assert sum(context["input_tokens"] for context in result["host_contexts"]) == 400


class TestCodexContextUsage:
    def test_collect_keeps_parent_and_worker_usage_separate(self, tmp_path):
        sessions_root = tmp_path / "sessions"
        rollout_dir = sessions_root / "2026" / "10" / "04"
        rollout_dir.mkdir(parents=True)
        main_file = rollout_dir / "thread-1.jsonl"
        child_file = rollout_dir / "worker-1.jsonl"

        def write_rollout(path: Path, *, session_id: str, parent: str | None,
                          input_tokens: int, cached_tokens: int,
                          output_tokens: int, round_trips: int = 1) -> None:
            meta = {
                "session_id": session_id,
                "cwd": str(tmp_path),
                "thread_source": "main" if parent is None else "subagent",
            }
            if parent is not None:
                meta["parent_thread_id"] = parent
            token_count = {"type": "event_msg", "payload": {
                "type": "token_count",
                "info": {"total_token_usage": {
                    "input_tokens": input_tokens,
                    "cached_input_tokens": cached_tokens,
                    "cache_write_input_tokens": 0,
                    "output_tokens": output_tokens,
                }},
            }}
            records = [
                {"type": "session_meta", "payload": meta},
                {"type": "turn_context", "payload": {"model": "gpt-test"}},
                *[token_count for _ in range(round_trips)],
            ]
            path.write_text(
                "\n".join(json.dumps(record) for record in records) + "\n",
                encoding="utf-8",
            )

        write_rollout(
            main_file, session_id="thread-1", parent=None,
            input_tokens=40, cached_tokens=10, output_tokens=3,
            round_trips=2,
        )
        write_rollout(
            child_file, session_id="worker-1", parent="thread-1",
            input_tokens=70, cached_tokens=20, output_tokens=5,
        )
        parser = CodexSessionTranscriptParser(
            tmp_path, thread_id="thread-1", sessions_root=sessions_root,
        )

        result = parser.collect()

        assert {context["host_context_id"] for context in result["host_contexts"]} == {
            "openai:thread-1", "openai:worker-1",
        }
        assert sum(context["input_tokens"] for context in result["host_contexts"]) == 80
        assert result["input_tokens"] == 80
        assert {
            context["host_context_id"]: context["round_trips"]
            for context in result["host_contexts"]
        } == {"openai:thread-1": 2, "openai:worker-1": 1}

    def test_flat_subagent_directory_is_not_a_runtime_source(self, tmp_path, monkeypatch):
        """旧的 session 目录扁平 subagents 路径不得再被读取。"""
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        main_file = session_dir / "session.jsonl"
        flat_dir = session_dir / "subagents"
        flat_dir.mkdir(parents=True, exist_ok=True)
        main_file.write_text("")
        (flat_dir / "agent-old.jsonl").write_text(json.dumps({
            "type": "assistant",
            "message": {
                "id": "old",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        }) + "\n")

        class FakeParser(SessionTranscriptParser):
            def _find_latest_session(self):
                return main_file

        result = FakeParser(tmp_path).collect()
        assert result["input_tokens"] == 0
        assert result["message_count"] == 0

    def test_collect_keeps_empty_projection_when_main_read_fails(
        self, tmp_path, monkeypatch
    ):
        session_file = tmp_path / "session.jsonl"
        session_file.write_text("", encoding="utf-8")

        class FailingParser(SessionTranscriptParser):
            def _find_latest_session(self):
                return session_file

            def _read_incremental(self, filepath, offset):
                raise OSError("session disappeared")

        result = FailingParser(tmp_path).collect()
        assert result["input_tokens"] == 0
        assert result["message_count"] == 0

    def test_collect_skips_a_failed_subagent_file(self, tmp_path):
        session_file = tmp_path / "session.jsonl"
        session_file.write_text("", encoding="utf-8")
        subagent_dir = session_file.parent / session_file.stem / "subagents"
        subagent_dir.mkdir(parents=True)
        (subagent_dir / "agent-failing.jsonl").write_text("", encoding="utf-8")

        class FailingSubagentParser(SessionTranscriptParser):
            def _find_latest_session(self):
                return session_file

            def _read_incremental(self, filepath, offset):
                if filepath.name.startswith("agent-"):
                    raise ValueError("bad subagent transcript")
                return offset, 0, 0, 0, 0, set(), 0, True

        result = FailingSubagentParser(tmp_path).collect()
        assert result["input_tokens"] == 0

    def test_find_latest_session_and_incremental_read_fail_closed(
        self, tmp_path, monkeypatch
    ):
        parser = SessionTranscriptParser(tmp_path)
        original_glob = Path.glob

        def failing_glob(path, pattern):
            if path == parser._session_dir:
                raise OSError("permission denied")
            return original_glob(path, pattern)

        monkeypatch.setattr(Path, "glob", failing_glob)
        assert parser._find_latest_session() is None
        assert parser._read_incremental(tmp_path / "missing.jsonl", 4)[0] == 4


class TestSessionTranscriptParserReset:
    def test_reset_clears_state(self, tmp_path, monkeypatch):
        """reset() clears offset and seen IDs for a fresh start."""
        encoded = _encode_cwd(str(tmp_path))
        session_dir = Path.home() / ".claude" / "projects" / encoded
        session_dir.mkdir(parents=True, exist_ok=True)

        jsonl_file = session_dir / "session.jsonl"
        jsonl_file.write_text(json.dumps({
            "type": "assistant",
            "message": {
                "id": "msg_001",
                "model": "claude",
                "usage": {"input_tokens": 100, "output_tokens": 50},
            },
        }) + "\n")

        def fake_find(self):
            return jsonl_file
        monkeypatch.setattr(
            SessionTranscriptParser, "_find_latest_session", fake_find)

        parser = SessionTranscriptParser(tmp_path)
        r1 = parser.collect()
        assert r1["input_tokens"] == 100

        parser.reset()
        r2 = parser.collect()
        # After reset, same message should be read again
        assert r2["input_tokens"] == 100
        assert r2["message_count"] == 1


class TestCreateParser:
    def test_returns_none_when_ae_metrics_disabled(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AE_METRICS", "0")
        monkeypatch.setenv("AE_TOKEN_TRACKING", "1")
        assert create_parser(tmp_path) is None

    def test_returns_none_when_token_tracking_disabled(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AE_METRICS", "1")
        monkeypatch.setenv("AE_TOKEN_TRACKING", "0")
        assert create_parser(tmp_path) is None

    def test_returns_none_when_both_disabled(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AE_METRICS", "0")
        monkeypatch.setenv("AE_TOKEN_TRACKING", "0")
        assert create_parser(tmp_path) is None

    def test_returns_none_when_env_vars_missing(self, tmp_path, monkeypatch):
        monkeypatch.delenv("AE_METRICS", raising=False)
        monkeypatch.delenv("AE_TOKEN_TRACKING", raising=False)
        assert create_parser(tmp_path) is None

    def test_returns_parser_when_both_enabled(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AE_METRICS", "1")
        monkeypatch.setenv("AE_TOKEN_TRACKING", "1")
        monkeypatch.setenv("CLAUDE_CODE", "1")
        monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
        monkeypatch.delenv("CODEX_SANDBOX", raising=False)
        parser = create_parser(tmp_path)
        assert parser is not None
        assert isinstance(parser, SessionTranscriptParser)

    def test_returns_codex_parser_for_native_thread(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("AE_METRICS", "1")
        monkeypatch.setenv("AE_TOKEN_TRACKING", "1")
        monkeypatch.setenv("CODEX_THREAD_ID", "thread-1")
        monkeypatch.delenv("CLAUDE_CODE", raising=False)

        parser = create_parser(tmp_path)
        assert isinstance(parser, CodexSessionTranscriptParser)

    def test_returns_none_when_no_supported_host_is_detected(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("AE_METRICS", "1")
        monkeypatch.setenv("AE_TOKEN_TRACKING", "1")
        for name in (
            "AE_HOST_PLATFORM", "CLAUDE_PLUGIN_ROOT", "CODEX_PLUGIN_ROOT",
            "CODEX_THREAD_ID", "CODEX_SANDBOX", "CLAUDE_CODE",
            "CLAUDE_CODE_ENTRYPOINT", "ANTHROPIC_CLI",
        ):
            monkeypatch.delenv(name, raising=False)
        assert create_parser(tmp_path) is None
