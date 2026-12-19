"""SessionTranscriptParser — Claude Code JSONL session transcript parser (T110a).

Reads Claude Code's default JSONL session transcript files to extract per-tick
token usage in Agent-driven Tick mode. Claude Code writes each API response's
``usage`` block to ``~/.claude/projects/<encoded-cwd>/<uuid>.jsonl``.

Design ref: v5.6-Design-Loop.md, IMPLEMENTATION-TRACKER.md T110.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from auto_engineering.metrics.codex_transcript_parser import CodexSessionTranscriptParser
from auto_engineering.metrics.host_context_usage import host_context_usage

_logger = logging.getLogger(__name__)

# Claude Code session transcript directory
_CC_PROJECTS_DIR = Path.home() / ".claude" / "projects"
def _encode_cwd(cwd: str) -> str:
    """Encode a project directory path the same way Claude Code does.

    Claude Code replaces every path character outside ``[A-Za-z0-9-]`` with
    ``-`` when naming the project transcript directory.
    """
    return re.sub(r"[^A-Za-z0-9-]", "-", cwd)


class SessionTranscriptParser:
    """Incremental parser for Claude Code JSONL session transcripts.

    Reads ``type=="assistant"`` lines from the session JSONL, extracts
    ``message.usage``, and records positive cumulative deltas per transcript
    file and ``message.id`` so streamed updates are not lost or double-counted.

    Usage::

        parser = SessionTranscriptParser(project_root)
        usage = parser.collect()  # returns {input_tokens, output_tokens, model}
        # Next tick: parser.collect() reads only new lines
    """

    def __init__(self, project_root: str | Path) -> None:
        self._project_root = Path(project_root).resolve()
        self._encoded_cwd = _encode_cwd(str(self._project_root))
        config = os.environ.get("CLAUDE_CONFIG_DIR")
        projects = Path(config).expanduser().resolve() / "projects" if config else _CC_PROJECTS_DIR
        self._session_dir = projects / self._encoded_cwd
        self._offset: int = 0  # byte offset in the main session file
        self._message_usage: dict[tuple[str, str], tuple[int, int, int, int]] = {}
        self._current_session_file: Path | None = None
        self._subagent_offset: dict[str, int] = {}
        self._read_contexts: set[str] = set()

    # ---- public API ----------------------------------------------------

    def collect(self) -> dict[str, Any]:
        """Collect token usage from new JSONL lines since last call.

        Returns:
            dict with keys: input_tokens, output_tokens, model, message_count,
            source. All values are zero if no new data.
        """
        if not self._session_dir.exists():
            return self._empty_result()

        session_file = self._find_latest_session()
        if session_file is None:
            return self._empty_result()

        total_input = 0
        total_output = 0
        total_cache_read = 0
        total_cache_write = 0
        models: set[str] = set()
        message_count = 0
        host_contexts: list[dict[str, Any]] = []

        # Main session file — incremental read
        try:
            (
                new_offset, input_t, output_t, cache_read, cache_write,
                models_set, msg_count, read_succeeded,
            ) = self._read_incremental(session_file, self._offset)
            if not read_succeeded:
                raise OSError("session transcript was not readable")
            self._offset = new_offset
            total_input += input_t
            total_output += output_t
            total_cache_read += cache_read
            total_cache_write += cache_write
            models.update(models_set)
            message_count += msg_count
            context_key = str(session_file)
            if msg_count or any((input_t, cache_read, cache_write, output_t)):
                context = host_context_usage(
                    context_id=session_file.stem,
                    values=(input_t, cache_read, cache_write, output_t),
                    model=", ".join(sorted(models_set)),
                    round_trips=msg_count,
                    source="claude-transcript",
                    provider="anthropic",
                )
                if context_key not in self._read_contexts:
                    context["cumulative_snapshot"] = True
                host_contexts.append(context)
            self._read_contexts.add(context_key)
        except (json.JSONDecodeError, OSError):
            _logger.debug("Failed to read main session file", exc_info=True)

        # Claude stores workers under the current session's subagents directory.
        subagent_dir = session_file.parent / session_file.stem / "subagents"
        if subagent_dir.exists():
            try:
                for agent_file in sorted(subagent_dir.glob("agent-*.jsonl")):
                    fkey = str(agent_file)
                    sub_off = self._subagent_offset.get(fkey, 0)
                    try:
                        (
                            new_off, input_t, output_t, cache_read,
                            cache_write, models_set, msg_count, read_succeeded,
                        ) = self._read_incremental(agent_file, sub_off)
                        if not read_succeeded:
                            continue
                        self._subagent_offset[fkey] = new_off
                        total_input += input_t
                        total_output += output_t
                        total_cache_read += cache_read
                        total_cache_write += cache_write
                        models.update(models_set)
                        message_count += msg_count
                        snapshot = fkey not in self._read_contexts
                        if msg_count or any((input_t, cache_read, cache_write, output_t)):
                            context = host_context_usage(
                                context_id=agent_file.stem,
                                values=(input_t, cache_read, cache_write, output_t),
                                model=", ".join(sorted(models_set)),
                                round_trips=msg_count,
                                source="claude-transcript",
                                provider="anthropic",
                            )
                            if snapshot:
                                context["cumulative_snapshot"] = True
                            host_contexts.append(context)
                        self._read_contexts.add(fkey)
                    except (OSError, UnicodeDecodeError, ValueError):
                        _logger.debug(
                            "Failed to read subagent file %s", agent_file,
                            exc_info=True)
            except (OSError, ValueError):
                _logger.debug("Failed to scan subagent dir", exc_info=True)

        return {
            "input_tokens": total_input,
            "output_tokens": total_output,
            "cache_read_tokens": total_cache_read,
            "cache_write_tokens": total_cache_write,
            "model": ", ".join(sorted(models)) if models else "unknown",
            "message_count": message_count,
            "source": "transcript",
            "usage_source": "claude-transcript",
            "provider": "anthropic",
            "host_contexts": host_contexts,
        }

    def reset(self) -> None:
        """Reset parser state (offset + message usage) for a new session."""
        self._offset = 0
        self._message_usage.clear()
        self._subagent_offset.clear()
        self._current_session_file = None
        self._read_contexts.clear()

    # ---- internal ------------------------------------------------------

    def _find_latest_session(self) -> Path | None:
        """Find the most recently modified .jsonl session file."""
        try:
            candidates = sorted(
                self._session_dir.glob("*.jsonl"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            return candidates[0] if candidates else None
        except OSError:
            return None

    def _read_incremental(
        self, filepath: Path, offset: int,
    ) -> tuple[int, int, int, int, int, set[str], int, bool]:
        """Read new lines from *filepath* starting at *offset*.

        Returns (new_offset, input_tokens, output_tokens, models_set, msg_count).
        """
        try:
            stat = filepath.stat()
        except OSError:
            return offset, 0, 0, 0, 0, set(), 0, False

        file_size = stat.st_size
        if offset >= file_size:
            return offset, 0, 0, 0, 0, set(), 0, True

        with open(filepath, encoding="utf-8") as fh:
            fh.seek(offset)
            raw = fh.read()

        new_offset = offset + len(raw.encode("utf-8"))
        total_input = 0
        total_output = 0
        total_cache_read = 0
        total_cache_write = 0
        models: set[str] = set()
        msg_count = 0

        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("type") != "assistant":
                continue
            msg = entry.get("message", {})
            msg_id = msg.get("id", "")
            usage = msg.get("usage", {})
            if usage:
                usage_values = tuple(
                    int(usage.get(name, 0) or 0)
                    for name in (
                        "input_tokens",
                        "output_tokens",
                        "cache_read_input_tokens",
                        "cache_creation_input_tokens",
                    )
                )
                current = (
                    usage_values[0], usage_values[1],
                    usage_values[2], usage_values[3],
                )
                key = (str(filepath), msg_id) if msg_id else None
                previous = self._message_usage.get(key, (0, 0, 0, 0)) if key else (
                    0, 0, 0, 0
                )
                deltas = tuple(
                    max(value - previous[index], 0)
                    for index, value in enumerate(current)
                )
                total_input += deltas[0]
                total_output += deltas[1]
                total_cache_read += deltas[2]
                total_cache_write += deltas[3]
                if key is None or key not in self._message_usage:
                    msg_count += 1
                if key is not None:
                    self._message_usage[key] = (
                        max(current[0], previous[0]),
                        max(current[1], previous[1]),
                        max(current[2], previous[2]),
                        max(current[3], previous[3]),
                    )
            model = msg.get("model", "")
            if model:
                models.add(model)

        return (
            new_offset,
            total_input,
            total_output,
            total_cache_read,
            total_cache_write,
            models,
            msg_count,
            True,
        )

    def _empty_result(self) -> dict[str, Any]:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "model": "unknown",
            "message_count": 0,
            "source": "transcript",
            "usage_source": "claude-transcript",
            "provider": "anthropic",
            "host_contexts": [],
        }


def create_parser(
    project_root: str | Path,
) -> SessionTranscriptParser | CodexSessionTranscriptParser | None:
    """Factory: create a parser if AE_TOKEN_TRACKING is enabled.

    Returns None if token tracking is disabled (default), so callers can
    skip the JSONL I/O entirely.
    """
    from auto_engineering.config.runtime_config import get_default_config
    _cfg = get_default_config()
    if not _cfg.metrics_enabled:
        return None
    if not _cfg.token_tracking_enabled:
        return None
    from auto_engineering.host import HostPlatform, detect_host, usage_source_for
    platform = detect_host().platform
    if usage_source_for(platform) is None:
        return None
    if platform is HostPlatform.CLAUDE_CODE:
        return SessionTranscriptParser(project_root)
    if platform is HostPlatform.CODEX:
        thread_id = os.environ.get("CODEX_THREAD_ID")
        if thread_id:
            return CodexSessionTranscriptParser(
                project_root,
                thread_id=thread_id,
            )
    return None
