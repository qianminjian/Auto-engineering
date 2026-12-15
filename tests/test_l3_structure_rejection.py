"""结构负向场景必须在任何 Worker 之前停止。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from auto_engineering.cli import main
from auto_engineering.engine.state import EngineState
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType
from scripts.l3_structure_rejection import (
    L3StructureRejectionError,
    validate_structure_rejection,
)


def _event(
    event_type: LoopEventType, sequence: int, payload: dict,
    *, causation_id: str | None = None,
) -> LoopEvent:
    return LoopEvent.create(
        thread_id="negative-thread", sequence=sequence,
        event_type=event_type, payload=payload,
        correlation_id="negative-thread",
        causation_id=causation_id,
    )


def _negative_root(
    tmp_path: Path, *, gate_mutation: str | None = None,
) -> tuple[Path, str]:
    root = tmp_path / "negative"
    root.mkdir()
    design = root / "design.md"
    design.write_text("# 只有标题\n\n没有结构。\n", encoding="utf-8")
    digest = hashlib.sha256(design.read_bytes()).hexdigest()
    state = root / ".ae-state"
    state.mkdir()
    gate = {
        "action": "gate",
        "message_id": "negative-gate",
        "stage": "gap_scan",
        "thread_id": "negative-thread",
        "gate": {
            "id": "design_structure_preflight",
            "reason_code": "DESIGN_STRUCTURE_PREFLIGHT_REQUIRED",
        },
        "extensions": {"ae": {
            "runtime_revision": {"engine_build_id": "candidate-build"},
        }},
    }
    if gate_mutation == "wrong_gate":
        gate["gate"] = {"id": "other-gate"}
    elif gate_mutation == "wrong_build":
        gate["extensions"] = {"ae": {
            "runtime_revision": {"engine_build_id": "other-build"},
        }}
    elif gate_mutation == "spawn":
        gate["spawn"] = {"invocations": [{"worker_id": "worker-1"}]}
    with SQLiteEventStore(state / "events.db") as event_store:
        event_store.append([
            _event(LoopEventType.LOOP_INITIALIZED, 0, {
                "state": EngineState(thread_id="negative-thread").to_dict(),
            }),
            _event(LoopEventType.ACTION_ISSUED, 1, {"action": gate}),
        ])
    return root, digest


def _validate(root: Path, digest: str, *, design_path: str = "design.md") -> None:
    validate_structure_rejection(
        root, thread_id="negative-thread", design_path=design_path,
        design_sha256=digest, expected_build_id="candidate-build",
    )


def test_structure_gate_is_accepted_before_worker_start(tmp_path: Path) -> None:
    root, digest = _negative_root(tmp_path)
    _validate(root, digest)


def test_public_cli_structure_gate_can_be_rechecked_from_event_store(
    tmp_path: Path,
    codex_host_context: object,
) -> None:
    design = tmp_path / "design.md"
    design.write_text("# 只有标题\n\n没有结构。\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='negative-fixture'\n", encoding="utf-8",
    )
    (tmp_path / "negative_fixture").mkdir()
    result = CliRunner().invoke(main, [
        "dev-loop", "--init", "--design-doc", str(design),
        "--project-root", str(tmp_path),
    ])
    assert result.exit_code == 0, result.output
    action = json.loads(result.output.strip().splitlines()[-1])
    assert action["gate"]["id"] == "design_structure_preflight"
    validate_structure_rejection(
        tmp_path, thread_id=action["thread_id"], design_path="design.md",
        design_sha256=hashlib.sha256(design.read_bytes()).hexdigest(),
        expected_build_id=action["extensions"]["ae"]["runtime_revision"]["engine_build_id"],
    )


def test_unstructured_design_is_first_action_in_empty_project(
    tmp_path: Path,
    codex_host_context: object,
) -> None:
    design = tmp_path / "design.md"
    design.write_text("# 只有标题\n\n没有结构。\n", encoding="utf-8")
    result = CliRunner().invoke(main, [
        "dev-loop", "--init", "--design-doc", str(design),
        "--project-root", str(tmp_path),
    ])
    assert result.exit_code == 0, result.output
    action = json.loads(result.output.strip().splitlines()[-1])
    assert action["action"] == "gate"
    validate_structure_rejection(
        tmp_path, thread_id=action["thread_id"], design_path="design.md",
        design_sha256=hashlib.sha256(design.read_bytes()).hexdigest(),
        expected_build_id=action["extensions"]["ae"]["runtime_revision"]["engine_build_id"],
    )
    status = CliRunner().invoke(main, [
        "dev-loop", "--status", "--format", "json",
        "--project-root", str(tmp_path),
    ])
    assert status.exit_code == 0, status.output
    summary = json.loads(status.output.strip().splitlines()[-1])
    assert "error_code" not in summary
    assert summary["active_action"]["message_id"] == action["message_id"]
    assert summary["active_action"]["gate"]["id"] == "design_structure_preflight"


def test_structure_gate_rejects_design_symlink_alias(tmp_path: Path) -> None:
    root, digest = _negative_root(tmp_path)
    (root / "alias.md").symlink_to(root / "design.md")
    with pytest.raises(L3StructureRejectionError):
        _validate(root, digest, design_path="alias.md")


@pytest.mark.parametrize("directory", [
    "outcomes", "worker-outcomes", "native-results", "worker-observations",
])
def test_structure_gate_rejects_worker_runtime_artifacts(
    tmp_path: Path, directory: str,
) -> None:
    root, digest = _negative_root(tmp_path)
    artifact_root = root / ".ae-state/host-runtime" / directory
    artifact_root.mkdir(parents=True)
    (artifact_root / "unexpected.json").write_text("{}", encoding="utf-8")
    with pytest.raises(L3StructureRejectionError):
        _validate(root, digest)


@pytest.mark.parametrize("mutation", [
    "valid_design", "changed_design", "wrong_gate", "wrong_build",
    "spawn", "result_accepted", "second_action",
])
def test_structure_rejection_fails_closed_on_contradictory_facts(
    tmp_path: Path, mutation: str,
) -> None:
    root, digest = _negative_root(
        tmp_path,
        gate_mutation=mutation if mutation in {"wrong_gate", "wrong_build", "spawn"} else None,
    )
    if mutation in {"valid_design", "changed_design"}:
        design = root / "design.md"
        design.write_text(
            "# 标题\n## 模块\n内容。\n" if mutation == "valid_design"
            else "# 被改写\n", encoding="utf-8",
        )
        if mutation == "valid_design":
            digest = hashlib.sha256(design.read_bytes()).hexdigest()
    else:
        database = root / ".ae-state/events.db"
        with SQLiteEventStore(database) as event_store:
            if mutation == "result_accepted":
                event_store.append([_event(
                    LoopEventType.RESULT_ACCEPTED, 2,
                    {"result_message_id": "forged-result"},
                    causation_id="negative-gate",
                )])
            elif mutation == "second_action":
                event_store.append([_event(
                    LoopEventType.ACTION_ISSUED, 2,
                    {"action": {"action": "architect", "spawn": {}}},
                )])
    with pytest.raises(L3StructureRejectionError):
        _validate(root, digest)
