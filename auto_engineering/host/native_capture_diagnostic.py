"""Persist bounded Claude native-result capture diagnostics without response text."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from auto_engineering.host.runtime_driver import HostRunLease
from auto_engineering.host.worker_artifact_repair import path_has_symlink_component
from auto_engineering.host.worker_observation import observation_relative_path

_REASONS = frozenset({
    "POST_TOOL_RESPONSE_MISSING",
    "NATIVE_RESULT_CAPTURE_FAILED",
})


def record_native_capture_diagnostic(
    project_root: Path,
    *,
    action_message_id: str,
    worker: Mapping[str, object],
    tool_name: str,
    tool_use_id: object,
    reason_code: str,
) -> bool:
    """Write only identity and failure metadata for one bound Worker."""

    worker_id = worker.get("worker_id")
    generation = worker.get("execution_generation")
    fencing_token = worker.get("fencing_token")
    if (
        not action_message_id
        or not isinstance(worker_id, str)
        or not isinstance(generation, int)
        or isinstance(generation, bool)
        or generation < 1
        or not isinstance(fencing_token, str)
        or len(fencing_token) != 64
        or tool_name not in {"Agent", "Task", "TaskOutput"}
        or reason_code not in _REASONS
    ):
        return False

    root = project_root.resolve()
    observation_relative = observation_relative_path(
        action_message_id, worker_id, generation
    )
    relative = observation_relative.parent.parent / "native-result-diagnostics" / observation_relative.name
    target = root / relative
    if path_has_symlink_component(root, relative) or root not in target.resolve().parents:
        return False

    payload: dict[str, object] = {
        "schema_version": "1.0",
        "action_message_id": action_message_id,
        "worker_id": worker_id,
        "execution_generation": generation,
        "fencing_token_sha256": hashlib.sha256(
            fencing_token.encode("utf-8")
        ).hexdigest(),
        "tool_name": tool_name,
        "tool_use_id_sha256": (
            hashlib.sha256(tool_use_id.encode("utf-8")).hexdigest()
            if isinstance(tool_use_id, str) and tool_use_id
            else None
        ),
        "reason_code": reason_code,
        "observed_at": datetime.now(UTC).isoformat(),
    }
    encoded = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if path_has_symlink_component(root, relative):
            return False
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
        )
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, target)
        finally:
            Path(temporary_name).unlink(missing_ok=True)
    except OSError:
        return False
    return True


def record_post_tool_diagnostic(
    project_root: Path,
    lease: HostRunLease | None,
    worker: Mapping[str, object] | None,
    payload: Mapping[str, object],
    reason_code: str,
) -> bool:
    """Record a failure only when the active Action/Worker identity is known."""

    tool_name = payload.get("tool_name")
    if lease is None or worker is None or not isinstance(tool_name, str):
        return False
    return record_native_capture_diagnostic(
        project_root,
        action_message_id=lease.action_message_id,
        worker=worker,
        tool_name=tool_name,
        tool_use_id=payload.get("tool_use_id"),
        reason_code=reason_code,
    )


__all__ = ["record_native_capture_diagnostic", "record_post_tool_diagnostic"]
