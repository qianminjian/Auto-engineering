"""隐私受限的宿主 watchdog 运行快照。"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO


class WatchdogDiagnostics:
    """只写入有界状态指标；诊断写入失败不得影响 watchdog 决策。"""

    HEARTBEAT_SECONDS = 30.0
    MAX_RECORDS = 1024
    TERMINAL_RECORD_RESERVE = 8
    MAX_STOP_ATTEMPTS = 3
    STOP_RETRY_INTERVAL_SECONDS = 5.0

    def __init__(
        self,
        path: Path | None,
        *,
        started: float,
        max_idle: float,
        max_runtime: float | None,
    ) -> None:
        self._stream: TextIO | None = None
        self._records = 0
        self._started = started
        self._max_idle = max_idle
        self._max_runtime = max_runtime
        self._last_sample = started
        self._last_native_active: bool | None = None
        self._state_changed_since_sample = False
        self._now = started
        self._idle_age = 0.0
        self._output_bytes = 0
        self._native_wait_active: bool | None = None
        self._stop_attempts = 0
        self._last_stop_attempt: float | None = None
        self._stop_marker: Path | None = None
        self._stop_confirmed = False
        self._stop_exhaustion_logged = False
        self._warning_printed = False
        if path is not None:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                descriptor = os.open(path, flags, 0o600)
                self._stream = os.fdopen(descriptor, "w", encoding="utf-8")
            except OSError:
                self._warn_unavailable()

    def _warn_unavailable(self) -> None:
        if not self._warning_printed:
            print("WATCHDOG_DIAGNOSTICS_UNAVAILABLE", file=sys.stderr, flush=True)
            self._warning_printed = True

    def _write(
        self,
        event: str,
        *,
        now: float,
        idle_age: float,
        output_bytes: int,
        state_changed: bool,
        native_wait_active: bool | None,
        stop_marker: str | None = None,
        stop_confirmed: bool | None = None,
        stop_attempt: int | None = None,
    ) -> None:
        stream = self._stream
        if stream is None:
            return
        if self._records >= self.MAX_RECORDS:
            self.close()
            return
        heartbeat_limit = max(1, self.MAX_RECORDS - self.TERMINAL_RECORD_RESERVE)
        if event == "heartbeat" and self._records >= heartbeat_limit:
            return
        record: dict[str, object] = {
            "event": event,
            "elapsed_seconds": round(max(0.0, now - self._started), 3),
            "idle_age_seconds": round(max(0.0, idle_age), 3),
            "output_bytes": max(0, output_bytes),
            "state_changed": state_changed,
            "native_wait_active": native_wait_active,
            "max_idle_seconds": self._max_idle,
            "max_runtime_seconds": self._max_runtime,
        }
        if stop_marker is not None:
            record["stop_marker"] = stop_marker
            record["stop_confirmed"] = stop_confirmed
            record["stop_attempt"] = stop_attempt
        try:
            stream.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            self._records += 1
        except (OSError, ValueError):
            self.close()
            self._warn_unavailable()

    def started(self, *, output_bytes: int) -> None:
        self._output_bytes = output_bytes
        self._write(
            "started",
            now=self._started,
            idle_age=0.0,
            output_bytes=output_bytes,
            state_changed=False,
            native_wait_active=None,
        )

    def started_from_file(self, path: Path) -> int:
        try:
            output_bytes = path.stat().st_size
        except OSError:
            output_bytes = 0
        self.started(output_bytes=output_bytes)
        return output_bytes

    def observe(
        self,
        *,
        now: float,
        idle_age: float,
        output_bytes: int,
        state_changed: bool,
        native_wait_active: bool,
    ) -> None:
        self._now = now
        self._idle_age = idle_age
        self._output_bytes = output_bytes
        self._native_wait_active = native_wait_active
        self._state_changed_since_sample |= state_changed
        native_transition = native_wait_active != self._last_native_active
        if now - self._last_sample < self.HEARTBEAT_SECONDS and not native_transition:
            return
        self._write(
            "heartbeat",
            now=now,
            idle_age=idle_age,
            output_bytes=output_bytes,
            state_changed=self._state_changed_since_sample,
            native_wait_active=native_wait_active,
        )
        self._last_sample = now
        self._last_native_active = native_wait_active
        self._state_changed_since_sample = False

    def request_stop(
        self,
        marker_path: Path,
        *,
        markers: dict[str, Path],
        terminate: Callable[[], bool],
    ) -> None:
        if self._stop_confirmed:
            return
        if self._stop_marker is None:
            self._stop_marker = marker_path
        elif self._stop_marker != marker_path:
            return
        if self._stop_attempts >= self.MAX_STOP_ATTEMPTS:
            if not self._stop_exhaustion_logged:
                self._write(
                    "stop_exhausted",
                    now=self._now,
                    idle_age=self._idle_age,
                    output_bytes=self._output_bytes,
                    state_changed=self._state_changed_since_sample,
                    native_wait_active=self._native_wait_active,
                    stop_marker=next(
                        (kind for kind, path in markers.items() if path == marker_path),
                        "other",
                    ),
                    stop_confirmed=False,
                    stop_attempt=self._stop_attempts,
                )
                print(
                    "WATCHDOG_STOP_RETRIES_EXHAUSTED: 停止请求已达上限，仍在监控宿主。",
                    file=sys.stderr,
                    flush=True,
                )
                self._stop_exhaustion_logged = True
            return
        if (
            self._last_stop_attempt is not None
            and self._now - self._last_stop_attempt < self.STOP_RETRY_INTERVAL_SECONDS
        ):
            return
        self._stop_attempts += 1
        self._last_stop_attempt = self._now
        confirmed = terminate()
        self._stop_confirmed = confirmed
        marker_kind = next(
            (kind for kind, path in markers.items() if path == marker_path), "other"
        )
        self._write(
            "stop_requested",
            now=self._now,
            idle_age=self._idle_age,
            output_bytes=self._output_bytes,
            state_changed=self._state_changed_since_sample,
            native_wait_active=self._native_wait_active,
            stop_marker=marker_kind,
            stop_confirmed=confirmed,
            stop_attempt=self._stop_attempts,
        )
        if not confirmed:
            print(
                "WATCHDOG_STOP_UNCONFIRMED: 未确认宿主已停止，继续监控其进程。",
                file=sys.stderr,
                flush=True,
            )

    def stop_requester(
        self,
        *,
        markers: dict[str, Path],
        terminate: Callable[[Path], bool],
    ) -> Callable[[Path], None]:
        def request(marker_path: Path) -> None:
            self.request_stop(
                marker_path,
                markers=markers,
                terminate=lambda: terminate(marker_path),
            )

        return request

    def controller_lost(self, *, now: float, idle_age: float, output_bytes: int) -> None:
        self._write(
            "controller_lost",
            now=now,
            idle_age=idle_age,
            output_bytes=output_bytes,
            state_changed=False,
            native_wait_active=None,
        )

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.close()
            except OSError:
                self._warn_unavailable()
