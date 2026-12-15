"""新版场景来源检查不得只相信 artifact 的安装声明。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.l3_product_scenarios import (
    L3ProductSourceError,
    validate_dual_host_l3_sources,
    validate_l3_product_sources,
    verify_l3_manifest,
)
from scripts.product_acceptance import _read_candidate_build_info
from tests.test_collect_l3_scenarios import _collect, _setup
from tests.test_l3_core_scenarios import _bundle
from tests.test_product_evidence_collector import _fixture_installation_registry


def _fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict, Path]:
    manifest, archive = _bundle(tmp_path)
    candidate = _read_candidate_build_info(archive)
    registry = _fixture_installation_registry(
        tmp_path, manifest["host"], candidate["build_id"],
        candidate["content_sha256"],
    )
    manifest["installation_registry"] = registry
    monkeypatch.setattr(
        "scripts.l3_product_scenarios.probe_installed_plugin",
        lambda host, expected_build_id, expected_content_sha256: registry,
    )
    return manifest, archive


def test_product_sources_recheck_installed_candidate_without_l3_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest, archive = _fixture(tmp_path, monkeypatch)
    result = validate_l3_product_sources(manifest, archive=archive)
    assert result["status"] == "product_sources_verified"
    assert "L3" not in result


@pytest.mark.parametrize("problem", [
    "missing_registry", "changed_registry", "different_live_installation",
])
def test_product_sources_reject_unbound_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str,
) -> None:
    manifest, archive = _fixture(tmp_path, monkeypatch)
    if problem == "missing_registry":
        del manifest["installation_registry"]
    elif problem == "changed_registry":
        manifest["installation_registry"] = {
            **manifest["installation_registry"], "build_id": "other-build",
        }
    else:
        observed = {
            **manifest["installation_registry"], "plugin_root": "/tmp/other",
        }
        monkeypatch.setattr(
            "scripts.l3_product_scenarios.probe_installed_plugin",
            lambda host, expected_build_id, expected_content_sha256: observed,
        )
    with pytest.raises(L3ProductSourceError):
        validate_l3_product_sources(manifest, archive=archive)


def test_saved_manifest_rechecks_raw_sources_after_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    baseline, archive = _setup(tmp_path, monkeypatch)
    output = tmp_path / "manifest.json"
    _collect(baseline, archive, output)
    assert verify_l3_manifest(output, archive=archive)["status"] == "product_sources_verified"
    root = Path(baseline["scenarios"]["structure_rejection"]["root"])
    (root / "host-output.jsonl").write_text("changed\n", encoding="utf-8")
    with pytest.raises(L3ProductSourceError):
        verify_l3_manifest(output, archive=archive)


def test_verifier_help_works_outside_repository(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / "scripts/l3_product_scenarios.py"
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--manifest" in result.stdout


def test_verifier_rejects_invalid_saved_manifest(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    path.write_text("not-json", encoding="utf-8")
    with pytest.raises(L3ProductSourceError, match="L3_MANIFEST_INVALID"):
        verify_l3_manifest(path, archive=tmp_path / "unused.tar.gz")


def test_dual_host_cli_rejects_two_codex_manifests(tmp_path: Path) -> None:
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text('{"host":"codex"}', encoding="utf-8")
    second.write_text('{"host":"codex"}', encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts/l3_product_scenarios.py"
    result = subprocess.run(
        [sys.executable, str(script), "--manifest", str(first),
         "--manifest", str(second), "--archive", str(tmp_path / "candidate.tar.gz")],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 75
    assert "L3_BOTH_HOSTS_REQUIRED" in result.stderr


@pytest.mark.parametrize("invalid_host", [[], {}, 42, None])
def test_dual_host_sources_reject_malformed_host_with_contract_error(
    tmp_path: Path, invalid_host: object,
) -> None:
    manifests = [{"host": invalid_host}, {"host": "claude-code"}]
    with pytest.raises(L3ProductSourceError, match="L3_BOTH_HOSTS_REQUIRED"):
        validate_dual_host_l3_sources(
            manifests, archive=tmp_path / "candidate.tar.gz",
        )


def test_dual_host_sources_require_six_independent_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "candidate.tar.gz"
    archive.write_bytes(b"candidate")
    manifests = [{
        "host": host, "build_id": "candidate-build",
        "archive_sha256": "a" * 64,
        "scenarios": {
            name: {"root": str(tmp_path / host / name),
                   "thread_id": f"{host}-{name}"}
            for name in ("normal", "structure_rejection", "controlled_recovery")
        },
    } for host in ("codex", "claude-code")]
    monkeypatch.setattr(
        "scripts.l3_product_scenarios.validate_l3_product_sources",
        lambda item, archive: {
            "status": "product_sources_verified",
            "host": item["host"], "build_id": item["build_id"],
            "archive_sha256": item["archive_sha256"],
        },
    )
    result = validate_dual_host_l3_sources(manifests, archive=archive)
    assert result["status"] == "dual_host_sources_verified"
    assert len(result["evidence_sha256"]) == 64
    reversed_result = validate_dual_host_l3_sources(
        list(reversed(manifests)), archive=archive,
    )
    assert reversed_result["evidence_sha256"] == result["evidence_sha256"]
    manifests[1]["scenarios"]["normal"]["thread_id"] = "changed-thread"
    changed = validate_dual_host_l3_sources(manifests, archive=archive)
    assert changed["evidence_sha256"] != result["evidence_sha256"]
    manifests[1]["scenarios"]["normal"]["thread_id"] = "claude-code-normal"
    manifests[1]["scenarios"]["normal"]["root"] = (
        manifests[0]["scenarios"]["normal"]["root"]
    )
    with pytest.raises(L3ProductSourceError, match="L3_ROOT_REUSED"):
        validate_dual_host_l3_sources(manifests, archive=archive)


@pytest.mark.parametrize("problem", [
    "same_host", "mixed_build", "mixed_archive", "same_thread",
])
def test_dual_host_sources_reject_mixed_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str,
) -> None:
    manifests = [{
        "host": host, "build_id": "candidate-build",
        "archive_sha256": "a" * 64,
        "scenarios": {
            name: {"root": str(tmp_path / host / name),
                   "thread_id": f"{host}-{name}"}
            for name in ("normal", "structure_rejection", "controlled_recovery")
        },
    } for host in ("codex", "claude-code")]
    monkeypatch.setattr(
        "scripts.l3_product_scenarios.validate_l3_product_sources",
        lambda item, archive: {
            "status": "product_sources_verified",
            "host": item["host"], "build_id": item["build_id"],
            "archive_sha256": item["archive_sha256"],
        },
    )
    if problem == "same_host":
        manifests[1]["host"] = "codex"
    elif problem == "mixed_build":
        manifests[1]["build_id"] = "other-build"
    elif problem == "mixed_archive":
        manifests[1]["archive_sha256"] = "b" * 64
    else:
        manifests[1]["scenarios"]["normal"]["thread_id"] = (
            manifests[0]["scenarios"]["normal"]["thread_id"]
        )
    with pytest.raises(L3ProductSourceError):
        validate_dual_host_l3_sources(manifests, archive=tmp_path / "candidate.tar.gz")


def test_dual_host_sources_reject_nested_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifests = [{
        "host": host, "build_id": "candidate-build",
        "archive_sha256": "a" * 64,
        "scenarios": {
            name: {"root": str(tmp_path / host / name),
                   "thread_id": f"{host}-{name}"}
            for name in ("normal", "structure_rejection", "controlled_recovery")
        },
    } for host in ("codex", "claude-code")]
    monkeypatch.setattr(
        "scripts.l3_product_scenarios.validate_l3_product_sources",
        lambda item, archive: {
            "status": "product_sources_verified",
            "host": item["host"], "build_id": item["build_id"],
            "archive_sha256": item["archive_sha256"],
        },
    )
    manifests[1]["scenarios"]["normal"]["root"] = str(
        tmp_path / "codex" / "normal" / "nested",
    )
    with pytest.raises(L3ProductSourceError, match="L3_ROOT_OVERLAP"):
        validate_dual_host_l3_sources(manifests, archive=tmp_path / "candidate.tar.gz")
