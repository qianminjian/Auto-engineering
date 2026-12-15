"""新版 L3 组合证据必须绑定互异的真实项目根。"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from auto_engineering.engine.state import EngineState
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType
from scripts.l3_scenario_binding import (
    L3ScenarioBindingError,
    fixed_l3_design_digests,
    validate_l3_bindings,
)


def _manifest(tmp_path: Path) -> dict[str, object]:
    scenarios: dict[str, dict[str, str]] = {}
    for name in ("normal", "structure_rejection", "controlled_recovery"):
        root = tmp_path / name
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        design = root / "design.md"
        design.write_text(f"# {name}\n", encoding="utf-8")
        state = root / ".ae-state"
        state.mkdir()
        thread_id = f"thread-{name}"
        with SQLiteEventStore(state / "events.db") as event_store:
            event_store.append([LoopEvent.create(
                thread_id=thread_id,
                sequence=0,
                event_type=LoopEventType.LOOP_INITIALIZED,
                payload={"state": EngineState(thread_id=thread_id).to_dict()},
                correlation_id=thread_id,
            )])
        scenarios[name] = {
            "root": str(root),
            "design_path": "design.md",
            "design_sha256": hashlib.sha256(design.read_bytes()).hexdigest(),
            "thread_id": thread_id,
        }
    return {
        "schema_version": "1.4",
        "host": "codex",
        "build_id": "candidate-build",
        "archive_sha256": "a" * 64,
        "scenarios": scenarios,
    }


def _expected_designs(manifest: dict[str, object]) -> dict[str, str]:
    scenarios = manifest["scenarios"]
    assert isinstance(scenarios, dict)
    return {
        name: item["design_sha256"]
        for name, item in scenarios.items()
        if isinstance(item, dict)
    }


def _validate(
    manifest: dict[str, object], *, expected_designs: dict[str, str] | None = None,
) -> None:
    validate_l3_bindings(
        manifest,
        expected_host="codex",
        expected_build_id="candidate-build",
        expected_archive_sha256="a" * 64,
        expected_design_sha256=(
            expected_designs if expected_designs is not None
            else _expected_designs(manifest)
        ),
    )


def test_three_distinct_git_roots_with_bound_designs_are_accepted(
    tmp_path: Path,
) -> None:
    _validate(_manifest(tmp_path))


def test_nested_git_repository_cannot_be_an_independent_scenario(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    scenarios = manifest["scenarios"]
    assert isinstance(scenarios, dict)
    nested = tmp_path / "normal" / "recovery"
    (tmp_path / "controlled_recovery").rename(nested)
    scenarios["controlled_recovery"]["root"] = str(nested)
    with pytest.raises(L3ScenarioBindingError, match="L3_ROOT_OVERLAP"):
        _validate(manifest)


@pytest.mark.parametrize("problem", [
    "missing_scenario", "same_root", "same_thread", "wrong_design_digest",
    "wrong_build", "wrong_archive", "wrong_host", "nested_directory",
    "thread_not_in_store",
])
def test_scenario_manifest_rejects_mixed_or_unbound_sources(
    tmp_path: Path, problem: str,
) -> None:
    manifest = _manifest(tmp_path)
    scenarios = manifest["scenarios"]
    assert isinstance(scenarios, dict)
    normal = scenarios["normal"]
    recovery = scenarios["controlled_recovery"]
    assert isinstance(normal, dict) and isinstance(recovery, dict)
    if problem == "missing_scenario":
        del scenarios["structure_rejection"]
    elif problem == "same_root":
        recovery["root"] = normal["root"]
    elif problem == "same_thread":
        recovery["thread_id"] = normal["thread_id"]
    elif problem == "wrong_design_digest":
        recovery["design_sha256"] = "b" * 64
    elif problem == "wrong_build":
        manifest["build_id"] = "other-build"
    elif problem == "wrong_archive":
        manifest["archive_sha256"] = "b" * 64
    elif problem == "wrong_host":
        manifest["host"] = "claude-code"
    elif problem == "thread_not_in_store":
        recovery["thread_id"] = "thread-invented"
    else:
        recovery["root"] = str(Path(str(recovery["root"])) / "subdir")
    with pytest.raises(L3ScenarioBindingError):
        _validate(manifest)


def test_scenario_manifest_rejects_symlink_alias(
    tmp_path: Path,
) -> None:
    manifest = _manifest(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / "normal", target_is_directory=True)
    scenarios = manifest["scenarios"]
    assert isinstance(scenarios, dict)
    recovery = scenarios["controlled_recovery"]
    assert isinstance(recovery, dict)
    recovery["root"] = str(alias)
    with pytest.raises(L3ScenarioBindingError):
        _validate(manifest)


def test_scenario_manifest_rejects_self_consistent_design_replacement(
    tmp_path: Path,
) -> None:
    manifest = _manifest(tmp_path)
    fixed_designs = _expected_designs(manifest)
    scenarios = manifest["scenarios"]
    assert isinstance(scenarios, dict)
    normal = scenarios["normal"]
    assert isinstance(normal, dict)
    design = Path(str(normal["root"])) / "design.md"
    design.write_text("# 被替换的另一份设计\n", encoding="utf-8")
    normal["design_sha256"] = hashlib.sha256(design.read_bytes()).hexdigest()
    with pytest.raises(L3ScenarioBindingError):
        _validate(manifest, expected_designs=fixed_designs)


def test_fixed_design_digests_are_read_from_candidate_archive(
    tmp_path: Path,
) -> None:
    from scripts.build_release import build_archive

    root = Path(__file__).parents[1]
    archive = tmp_path / "candidate.tar.gz"
    build_archive(root, archive)
    expected = fixed_l3_design_digests(archive)
    for scenario, filename in (
        ("normal", "l3_canary_design.md"),
        ("controlled_recovery", "l3_canary_design.md"),
        ("structure_rejection", "l3_structure_rejection_design.md"),
    ):
        source = root / "tests/fixtures/golden" / filename
        assert expected[scenario] == hashlib.sha256(source.read_bytes()).hexdigest()
