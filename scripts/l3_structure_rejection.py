"""L3 结构负向场景的 EventStore 与设计原文复核。"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path, PurePosixPath

from auto_engineering.engine.design_doc import DesignDoc
from auto_engineering.loop.design_preflight import (
    DESIGN_STRUCTURE_PREFLIGHT_REQUIRED,
    inspect_design_doc,
)
from auto_engineering.loop.event_store import SQLiteEventStore
from scripts.event_store_paths import EventStorePathError, project_event_store_path


class L3StructureRejectionError(ValueError):
    """结构负向场景缺少可信的首个 Gate 事实。"""


def validate_structure_rejection(
    root: Path,
    *,
    thread_id: str,
    design_path: str,
    design_sha256: str,
    expected_build_id: str,
) -> None:
    """验证坏设计在首个 Action 即被结构 Gate 拦下。"""

    project = root.resolve()
    relative = PurePosixPath(design_path)
    if (
        relative.is_absolute() or ".." in relative.parts
        or "\\" in design_path or relative.as_posix() != design_path
    ):
        raise L3StructureRejectionError("L3_STRUCTURE_DESIGN_INVALID")
    raw_design = project / design_path
    design = raw_design.resolve()
    if (
        not design.is_relative_to(project)
        or not design.is_file()
        or raw_design.is_symlink()
    ):
        raise L3StructureRejectionError("L3_STRUCTURE_DESIGN_INVALID")
    try:
        if hashlib.sha256(design.read_bytes()).hexdigest() != design_sha256:
            raise L3StructureRejectionError("L3_STRUCTURE_DESIGN_INVALID")
        preflight = inspect_design_doc(DesignDoc.parse(design))
    except L3StructureRejectionError:
        raise
    except (OSError, ValueError) as exc:
        raise L3StructureRejectionError("L3_STRUCTURE_DESIGN_INVALID") from exc
    if preflight.valid or preflight.reason_code != DESIGN_STRUCTURE_PREFLIGHT_REQUIRED:
        raise L3StructureRejectionError("L3_STRUCTURE_DESIGN_NOT_REJECTABLE")
    try:
        database = project_event_store_path(project)
        with SQLiteEventStore(database, read_only=True) as event_store:
            if event_store.thread_ids() != [thread_id]:
                raise L3StructureRejectionError("L3_STRUCTURE_THREAD_MISMATCH")
            stream = event_store.load_stream(thread_id)
    except L3StructureRejectionError:
        raise
    except (EventStorePathError, OSError, sqlite3.Error, ValueError) as exc:
        raise L3StructureRejectionError("L3_STRUCTURE_EVENT_STORE_INVALID") from exc
    if not stream or stream[0].event_type.value != "LoopInitialized":
        raise L3StructureRejectionError("L3_STRUCTURE_THREAD_MISMATCH")
    actions = [
        event.to_dict()["payload"].get("action")
        for event in stream
        if event.event_type.value == "ActionIssued"
    ]
    if len(actions) != 1 or not isinstance(actions[0], dict):
        raise L3StructureRejectionError("L3_STRUCTURE_GATE_NOT_FIRST")
    gate_action = actions[0]
    gate = gate_action.get("gate")
    extensions = gate_action.get("extensions")
    ae = extensions.get("ae") if isinstance(extensions, dict) else None
    revision = ae.get("runtime_revision") if isinstance(ae, dict) else None
    if (
        gate_action.get("action") != "gate"
        or gate_action.get("stage") != "gap_scan"
        or gate_action.get("thread_id") != thread_id
        or "spawn" in gate_action
        or not isinstance(gate, dict)
        or gate.get("id") != "design_structure_preflight"
        or gate.get("reason_code") != DESIGN_STRUCTURE_PREFLIGHT_REQUIRED
        or not isinstance(revision, dict)
        or revision.get("engine_build_id") != expected_build_id
    ):
        raise L3StructureRejectionError("L3_STRUCTURE_GATE_INVALID")
    forbidden = {
        "ResultAccepted", "ResultRejectionRecorded", "GateResolved",
        "LoopCompleted", "LoopFailed",
    }
    if any(event.event_type.value in forbidden for event in stream):
        raise L3StructureRejectionError("L3_STRUCTURE_PREMATURE_RESULT")
    runtime = project / ".ae-state" / "host-runtime"
    if runtime.is_symlink():
        raise L3StructureRejectionError("L3_STRUCTURE_WORKER_ARTIFACT_PRESENT")
    for name in (
        "outcomes", "worker-outcomes", "native-results", "worker-observations",
    ):
        path = runtime / name
        try:
            if path.is_symlink() or (path.exists() and any(path.iterdir())):
                raise L3StructureRejectionError(
                    "L3_STRUCTURE_WORKER_ARTIFACT_PRESENT"
                )
        except (NotADirectoryError, PermissionError) as exc:
            raise L3StructureRejectionError(
                "L3_STRUCTURE_WORKER_ARTIFACT_PRESENT"
            ) from exc
