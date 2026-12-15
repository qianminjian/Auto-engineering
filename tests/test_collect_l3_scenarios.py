"""三场景采集必须从原始项目重建声明且不能覆盖历史证据。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.collect_l3_scenarios import (
    L3ScenarioCollectionError,
    collect_l3_scenarios,
)
from scripts.product_acceptance import _read_candidate_build_info
from tests.test_l3_core_scenarios import _bundle
from tests.test_product_evidence_collector import _fixture_installation_registry


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict, Path]:
    baseline, archive = _bundle(tmp_path)
    candidate = _read_candidate_build_info(archive)
    registry = _fixture_installation_registry(
        tmp_path, "codex", candidate["build_id"], candidate["content_sha256"],
    )
    for module in (
        "scripts.collect_l3_scenarios", "scripts.l3_product_scenarios",
    ):
        monkeypatch.setattr(
            f"{module}.probe_installed_plugin",
            lambda host, expected_build_id, expected_content_sha256: registry,
        )
    return baseline, archive


def _collect(baseline: dict, archive: Path, output: Path) -> dict:
    scenarios = baseline["scenarios"]
    return collect_l3_scenarios(
        archive=archive,
        host="codex",
        roots={name: Path(item["root"]) for name, item in scenarios.items()},
        normal_output=Path(scenarios["normal"]["root"]) / "host-output.jsonl",
        structure_output=(
            Path(scenarios["structure_rejection"]["root"]) / "host-output.jsonl"
        ),
        output=output,
    )


def test_collects_reverified_three_scenario_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    baseline, archive = _setup(tmp_path, monkeypatch)
    output = tmp_path / "evidence/three-scenarios.json"
    artifact = _collect(baseline, archive, output)
    assert json.loads(output.read_text(encoding="utf-8")) == artifact
    assert artifact["schema_version"] == "1.4"
    assert set(artifact["scenarios"]) == {
        "normal", "structure_rejection", "controlled_recovery",
    }
    with pytest.raises(L3ScenarioCollectionError):
        _collect(baseline, archive, output)


def test_missing_raw_host_output_does_not_write_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    baseline, archive = _setup(tmp_path, monkeypatch)
    root = Path(baseline["scenarios"]["normal"]["root"])
    (root / "host-output.jsonl").unlink()
    output = tmp_path / "evidence/three-scenarios.json"
    with pytest.raises(L3ScenarioCollectionError):
        _collect(baseline, archive, output)
    assert not output.exists()


def test_collector_help_works_outside_repository(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / "scripts/collect_l3_scenarios.py"
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--recovery-root" in result.stdout


def test_invalid_archive_does_not_write_scenario_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    baseline, _archive = _setup(tmp_path, monkeypatch)
    invalid = tmp_path / "invalid.tar.gz"
    invalid.write_bytes(b"invalid")
    output = tmp_path / "manifest.json"
    with pytest.raises(L3ScenarioCollectionError):
        _collect(baseline, invalid, output)
    assert not output.exists()
