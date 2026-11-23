"""Stop Report 的保守迁移与 Action 索引读取。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from auto_engineering.host.lease_lock import exclusive_file_lock
from auto_engineering.host.runtime_driver import fencing_token_for
from auto_engineering.host.stop_report_errors import HostStopReportIndexError

_INDEX_SCHEMA = "1.0"
_REPORT_NAME = re.compile(r"[0-9a-f]{64}\.json\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _identity(payload: Mapping[str, Any]) -> tuple[str, str, str, str]:
    values = (
        payload.get("thread_id"),
        payload.get("action_message_id"),
        payload.get("host_session_id"),
        payload.get("build_id"),
    )
    if not all(isinstance(value, str) and value for value in values):
        raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_MIGRATION_REQUIRED")
    return cast(tuple[str, str, str, str], values)


def _name(identity: tuple[str, str, str, str]) -> str:
    raw = ":".join(identity).encode("utf-8")
    return f"{hashlib.sha256(raw).hexdigest()}.json"


def _validated_identity(
    payload: Mapping[str, Any],
) -> tuple[str, str, str, str]:
    identity = _identity(payload)
    continuation = payload.get("continuation")
    action_identity = (
        continuation.get("action_identity")
        if isinstance(continuation, Mapping)
        else None
    )
    generation = (
        action_identity.get("execution_generation")
        if isinstance(action_identity, Mapping)
        else None
    )
    token = action_identity.get("fencing_token") if isinstance(action_identity, Mapping) else None
    if (
        payload.get("schema_version") != "1.0"
        or not isinstance(action_identity, Mapping)
        or action_identity.get("thread_id") != identity[0]
        or action_identity.get("message_id") != identity[1]
        or not isinstance(generation, int)
        or isinstance(generation, bool)
        or generation < 1
        or not isinstance(token, str)
        or token != fencing_token_for(identity[1], identity[2], generation)
    ):
        raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_MIGRATION_REQUIRED")
    return identity


def _validate_index_entries(entries: Mapping[str, Any]) -> None:
    for filename, entry in entries.items():
        if not isinstance(filename, str) or _REPORT_NAME.fullmatch(filename) is None:
            raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_INVALID")
        if not isinstance(entry, Mapping):
            raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_INVALID")
        try:
            identity = _identity(entry)
        except HostStopReportIndexError as exc:
            raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_INVALID") from exc
        digest = entry.get("sha256")
        size = entry.get("size")
        modified = entry.get("mtime_ns")
        if (
            filename != _name(identity)
            or not isinstance(digest, str)
            or _SHA256.fullmatch(digest) is None
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or not isinstance(modified, int)
            or isinstance(modified, bool)
        ):
            raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_INVALID")


def _read_payload(path: Path) -> tuple[bytes, Mapping[str, Any]]:
    try:
        if path.is_symlink() or not path.is_file():
            raise OSError("not a regular file")
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise HostStopReportIndexError(
            "HOST_STOP_REPORT_INDEX_MIGRATION_REQUIRED"
        ) from exc
    if not isinstance(value, Mapping):
        raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_MIGRATION_REQUIRED")
    return raw, value


def _entry(path: Path, raw: bytes, payload: Mapping[str, Any]) -> dict[str, Any]:
    identity = _validated_identity(payload)
    if path.name != _name(identity):
        raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_MIGRATION_REQUIRED")
    try:
        modified = path.stat().st_mtime_ns
    except OSError as exc:
        raise HostStopReportIndexError(
            "HOST_STOP_REPORT_INDEX_MIGRATION_REQUIRED"
        ) from exc
    return {
        "thread_id": identity[0],
        "action_message_id": identity[1],
        "host_session_id": identity[2],
        "build_id": identity[3],
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(raw),
        "mtime_ns": modified,
    }


def _load_or_migrate(root: Path, index_path: Path) -> dict[str, Any]:
    if index_path.is_symlink():
        raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_INVALID")
    if index_path.exists():
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_INVALID") from exc
        if (
            not isinstance(index, Mapping)
            or index.get("schema_version") != _INDEX_SCHEMA
            or not isinstance(index.get("reports"), Mapping)
        ):
            raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_INVALID")
        _validate_index_entries(index["reports"])
        return {"schema_version": _INDEX_SCHEMA, "reports": dict(index["reports"])}

    reports: dict[str, Any] = {}
    for path in sorted(root.glob("*.json")):
        raw, payload = _read_payload(path)
        reports[path.name] = _entry(path, raw, payload)
    index = {"schema_version": _INDEX_SCHEMA, "reports": reports}
    _write_index(index_path, index)
    return index


def _write_index(index_path: Path, index: Mapping[str, Any]) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".stop-report-index-", suffix=".tmp", dir=index_path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(index, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, index_path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def record_report(root: Path, index_path: Path, path: Path, payload: Mapping[str, Any]) -> None:
    """先暂存报告，再登记索引；崩溃后可按已提交索引完成报告替换。"""

    with exclusive_file_lock(index_path):
        index = _load_or_migrate(root, index_path)
        raw = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8") + b"\n"
        entry = _entry_for_expected_name(path.name, raw, payload)
        latest_modified = max(
            (
                value.get("mtime_ns", 0)
                for value in index["reports"].values()
                if isinstance(value, Mapping)
                and isinstance(value.get("mtime_ns"), int)
                and not isinstance(value.get("mtime_ns"), bool)
            ),
            default=0,
        )
        entry["mtime_ns"] = max(time.time_ns(), latest_modified + 1)
        index["reports"][path.name] = entry
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".stop-report-", suffix=".pending", dir=root
        )
        index_committed = False
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            _write_index(index_path, index)
            index_committed = True
            os.replace(temporary_name, path)
        finally:
            if not index_committed and os.path.exists(temporary_name):
                os.unlink(temporary_name)


def _recover_committed_report(
    root: Path,
    path: Path,
    entry: Mapping[str, Any],
) -> tuple[bytes, Mapping[str, Any]] | None:
    """若索引已提交而目标替换中断，从匹配的暂存报告完成原子替换。"""

    expected_digest = entry.get("sha256")
    expected_size = entry.get("size")
    for pending_path in root.glob(".stop-report-*.pending"):
        try:
            raw, payload = _read_payload(pending_path)
            identity = _validated_identity(payload)
        except HostStopReportIndexError:
            continue
        if (
            pending_path.is_symlink()
            or _name(identity) != path.name
            or entry.get("thread_id") != identity[0]
            or entry.get("action_message_id") != identity[1]
            or entry.get("host_session_id") != identity[2]
            or entry.get("build_id") != identity[3]
            or len(raw) != expected_size
            or hashlib.sha256(raw).hexdigest() != expected_digest
        ):
            continue
        try:
            os.replace(pending_path, path)
        except OSError:
            return None
        return raw, payload
    return None


def _entry_for_expected_name(
    filename: str, raw: bytes, payload: Mapping[str, Any]
) -> dict[str, Any]:
    identity = _validated_identity(payload)
    if filename != _name(identity):
        raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_IDENTITY_INVALID")
    return {
        "thread_id": identity[0],
        "action_message_id": identity[1],
        "host_session_id": identity[2],
        "build_id": identity[3],
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(raw),
        "mtime_ns": 0,
    }


def read_reports_for_action(
    root: Path,
    index_path: Path,
    thread_id: str,
    action_message_id: str,
) -> list[tuple[Mapping[str, Any], int]]:
    if not root.exists():
        return []
    with exclusive_file_lock(index_path):
        index = _load_or_migrate(root, index_path)
        entries: Mapping[str, Any] = index["reports"]
        present_names = {path.name for path in root.glob("*.json")}
        if present_names - entries.keys():
            raise HostStopReportIndexError("HOST_STOP_REPORT_INDEX_UNTRACKED_REPORT")
        matching = [
            (name, entry)
            for name, entry in entries.items()
            if entry.get("thread_id") == thread_id
            and entry.get("action_message_id") == action_message_id
        ]
        reports: list[tuple[Mapping[str, Any], int]] = []
        for name, entry in matching:
            path = root / name
            try:
                raw, payload = _read_payload(path)
                identity = _validated_identity(payload)
                valid = (
                    name == _name(identity)
                    and entry.get("thread_id") == identity[0]
                    and entry.get("action_message_id") == identity[1]
                    and entry.get("host_session_id") == identity[2]
                    and entry.get("build_id") == identity[3]
                    and entry.get("sha256") == hashlib.sha256(raw).hexdigest()
                    and entry.get("size") == len(raw)
                )
            except HostStopReportIndexError:
                valid = False
                payload = {}
            if not valid:
                recovered = _recover_committed_report(root, path, entry)
                if recovered is None:
                    raise HostStopReportIndexError(
                        "HOST_STOP_REPORT_INDEXED_REPORT_INVALID"
                    )
                raw, payload = recovered
            modified = entry.get("mtime_ns", 0)
            reports.append((payload, modified if isinstance(modified, int) else 0))
        return reports


__all__ = ["read_reports_for_action", "record_report"]
