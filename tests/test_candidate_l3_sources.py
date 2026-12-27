"""冻结候选和双宿主现场必须同时成立。"""
import hashlib
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from scripts import l3_product_scenarios, product_acceptance
from scripts.build_release import build_archive


@pytest.fixture(scope="module")
def archive(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_archive(
        Path(__file__).resolve().parents[1], tmp_path_factory.mktemp("release") / "loop.tar.gz",
    )


@pytest.fixture
def args(archive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    candidate = tmp_path / "loop.tar.gz"
    candidate.write_bytes(archive.read_bytes())
    info = product_acceptance._read_candidate_build_info(candidate)
    digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
    argv = [
        "product_acceptance.py", "--archive", str(candidate), "--version", info["version"],
        "--expected-build-id", info["build_id"], "--expected-archive-sha256", digest,
    ]
    for host in ("codex", "claude-code"):
        path = tmp_path / f"{host}.json"
        path.write_text(json.dumps({
            "schema_version": "1.4", "host": host, "build_id": info["build_id"],
            "archive_sha256": digest,
            "scenarios": {
                k: {"root": str(tmp_path / host / k), "thread_id": host + k}
                for k in ("normal", "structure_rejection", "controlled_recovery")
            },
        }))
        argv.extend(["--l3-manifest", str(path)])
    monkeypatch.setattr(sys, "argv", argv)
    return argv


def _observed(item: dict, *, archive: Path) -> dict:
    return {"status": "product_sources_verified", "host": item["host"],
            "build_id": item["build_id"], "archive_sha256": item["archive_sha256"]}


def test_extracted_candidate_checker_without_editable_install(
    archive: Path, tmp_path: Path,
) -> None:
    install = tmp_path / "installed"
    with tarfile.open(archive) as package:
        package.extractall(install, filter="data")
    info = json.loads((install / "build-info.json").read_text())
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(install / "scripts/check_release_candidate.py"),
         "--archive", str(archive), "--version", info["version"]],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["build_id"] == info["build_id"]
    assert report["archive_sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()


def test_extracted_cli_rechecks_raw_scenarios_without_checkout(
    args: list[str], tmp_path: Path,
) -> None:
    install = tmp_path / "installed"
    with tarfile.open(args[2]) as package:
        package.extractall(install, filter="data")
    result = subprocess.run(
        [sys.executable, "-I", str(install / "scripts/product_acceptance.py"), *args[1:]],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 2, result.stderr
    assert "L3_SCENARIO_INVALID" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


def test_bound_sources_never_issue_release_verdict(
    args: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(l3_product_scenarios, "validate_l3_product_sources", _observed)
    assert product_acceptance.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "dual_host_sources_verified"
    assert report["archive_sha256"] == args[8]
    assert report["build_id"] == args[6]
    assert report["version"] == args[4]
    assert "levels" not in report and "pass" not in report.values()


@pytest.mark.parametrize("case", ["mixed", "one", "no_digest", "no_build", "no_version"])
def test_incomplete_or_mixed_inputs_are_refused(args: list[str], case: str) -> None:
    if case == "mixed":
        args.extend(["--evidence", "old.json"])
    else:
        index = {"one": 11, "no_digest": 7, "no_build": 5, "no_version": 3}[case]
        del args[index:index + 2]
    with pytest.raises(SystemExit) as exc:
        product_acceptance.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("case", ["changed", "wrong_build", "wrong_digest", "old"])
def test_mismatched_sources_block_candidate(
    args: list[str], case: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def observe(item: dict, *, archive: Path) -> dict:
        if case == "changed":
            archive.write_bytes(b"changed")
        return _observed(item, archive=archive)

    monkeypatch.setattr(l3_product_scenarios, "validate_l3_product_sources", observe)
    if case != "changed":
        key = {"wrong_build": "build_id", "wrong_digest": "archive_sha256",
               "old": "schema_version"}[case]
        for path in (Path(args[10]), Path(args[12])):
            payload = json.loads(path.read_text())
            payload[key] = "1.3" if case == "old" else "a" * 64
            path.write_text(json.dumps(payload))
    with pytest.raises(product_acceptance.ProductAcceptanceError):
        product_acceptance.main()
