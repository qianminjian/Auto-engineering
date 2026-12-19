"""Codex rollout 主/子会话的增量用量采集。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from auto_engineering.metrics.host_context_usage import host_context_usage

_CODEX_SESSIONS_DIR = Path.home() / ".codex" / "sessions"


class CodexSessionTranscriptParser:
    """Incrementally project Codex rollout usage for one parent thread."""

    def __init__(
        self,
        project_root: str | Path,
        *,
        thread_id: str,
        sessions_root: Path | None = None,
    ) -> None:
        self._project_root = Path(project_root).resolve()
        self._thread_id = thread_id
        if sessions_root is None:
            home = os.environ.get("CODEX_HOME")
            sessions_root = Path(home) / "sessions" if home else _CODEX_SESSIONS_DIR
        self._sessions_root = sessions_root.expanduser().resolve()
        self._main_file: Path | None = None
        self._file_totals: dict[str, tuple[int, int, int, int]] = {}
        self._file_round_trips: dict[str, int] = {}
        self._read_contexts: set[str] = set()

    def collect(self) -> dict[str, Any]:
        main = self._main_file or self._find_main_file()
        if main is None:
            return self._empty_result()
        self._main_file = main
        files = [main]
        try:
            candidates = sorted(main.parent.glob("*.jsonl"))
        except OSError:
            candidates = []
        for candidate in candidates:
            if candidate != main and self._is_child(candidate):
                files.append(candidate)

        totals = [0, 0, 0, 0]
        models: set[str] = set()
        changed_files = 0
        host_contexts: list[dict[str, Any]] = []
        for path in files:
            current, model, found, current_round_trips = self._read_cumulative(path)
            if not found:
                continue
            key = str(path)
            cumulative_snapshot = key not in self._read_contexts
            previous = self._file_totals.get(key, (0, 0, 0, 0))
            previous_round_trips = self._file_round_trips.get(key, 0)
            round_trips = max(current_round_trips - previous_round_trips, 0)
            deltas = tuple(
                max(current[index] - previous[index], 0)
                for index in range(4)
            )
            for index, value in enumerate(deltas):
                totals[index] += value
            if any(deltas) or round_trips > 0:
                changed_files += 1
                context = host_context_usage(
                    context_id=path.stem,
                    values=(deltas[0], deltas[1], deltas[2], deltas[3]),
                    model=model,
                    round_trips=round_trips,
                    source="codex-rollout",
                    provider="openai",
                )
                if cumulative_snapshot:
                    context["cumulative_snapshot"] = True
                host_contexts.append(context)
            self._file_totals[key] = tuple(
                max(current[index], previous[index]) for index in range(4)
            )  # type: ignore[assignment]
            self._file_round_trips[key] = max(
                current_round_trips, previous_round_trips
            )
            self._read_contexts.add(key)
            if model:
                models.add(model)
        return {
            "input_tokens": totals[0],
            "output_tokens": totals[3],
            "cache_read_tokens": totals[1],
            "cache_write_tokens": totals[2],
            "model": ", ".join(sorted(models)) if models else "unknown",
            "message_count": changed_files,
            "source": "transcript",
            "usage_source": "codex-rollout",
            "provider": "openai",
            "host_contexts": host_contexts,
        }

    def reset(self) -> None:
        self._main_file = None
        self._file_totals.clear()
        self._file_round_trips.clear()
        self._read_contexts.clear()

    def _find_main_file(self) -> Path | None:
        try:
            candidates = sorted(
                self._sessions_root.rglob(f"*{self._thread_id}.jsonl"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            return None
        for candidate in candidates:
            meta = self._read_meta(candidate)
            if (
                meta.get("thread_source") != "subagent"
                and meta.get("session_id") == self._thread_id
                and self._same_project(meta.get("cwd"))
            ):
                return candidate
        return None

    def _is_child(self, path: Path) -> bool:
        meta = self._read_meta(path)
        return (
            meta.get("thread_source") == "subagent"
            and meta.get("parent_thread_id") == self._thread_id
            and self._same_project(meta.get("cwd"))
        )

    def _same_project(self, raw: object) -> bool:
        if not isinstance(raw, str) or not raw:
            return False
        try:
            return Path(raw).resolve() == self._project_root
        except OSError:
            return False

    @staticmethod
    def _read_meta(path: Path) -> dict[str, Any]:
        try:
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    entry = json.loads(line)
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("type") == "session_meta":
                        payload = entry.get("payload")
                        return dict(payload) if isinstance(payload, dict) else {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return {}

    @staticmethod
    def _read_cumulative(
        path: Path,
    ) -> tuple[tuple[int, int, int, int], str, bool, int]:
        latest: tuple[int, int, int, int] | None = None
        model = ""
        round_trips = 0
        try:
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(entry, dict):
                        continue
                    payload = entry.get("payload", {})
                    if not isinstance(payload, dict):
                        continue
                    if entry.get("type") == "turn_context":
                        value = payload.get("model")
                        if isinstance(value, str):
                            model = value
                    if not (
                        entry.get("type") == "event_msg"
                        and payload.get("type") == "token_count"
                    ):
                        continue
                    info = payload.get("info", {})
                    if not isinstance(info, dict):
                        continue
                    usage = info.get("total_token_usage")
                    if not isinstance(usage, dict):
                        continue
                    try:
                        raw_input = int(usage.get("input_tokens", 0) or 0)
                        cached = int(usage.get("cached_input_tokens", 0) or 0)
                        cache_write = int(
                            usage.get("cache_write_input_tokens", 0) or 0
                        )
                        output = int(usage.get("output_tokens", 0) or 0)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    round_trips += 1
                    latest = (
                        max(raw_input - cached - cache_write, 0),
                        cached,
                        cache_write,
                        output,
                    )
        except (OSError, UnicodeDecodeError):
            return (0, 0, 0, 0), model, False, 0
        return latest or (0, 0, 0, 0), model, latest is not None, round_trips

    @staticmethod
    def _empty_result() -> dict[str, Any]:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "model": "unknown",
            "message_count": 0,
            "source": "transcript",
            "usage_source": "codex-rollout",
            "provider": "openai",
            "host_contexts": [],
        }
