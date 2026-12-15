"""发布候选的版本、Build ID 与原始 tarball 字节必须同时绑定。"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.check_release_candidate import (
    ReleaseCandidateError,
    verify_release_candidate,
)
from tests.release_archive_fixtures import create_candidate_archive


def test_candidate_identity_accepts_matching_archive(tmp_path: Path) -> None:
    archive, build_id, _ = create_candidate_archive(tmp_path)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    result = verify_release_candidate(
        archive, version="5.8.0-rc.5",
        expected_archive_sha256=digest, expected_build_id=build_id,
    )
    assert result == {
        "version": "5.8.0-rc.5", "build_id": build_id,
        "archive_sha256": digest,
    }


@pytest.mark.parametrize("problem", ["version", "sha256", "build_id", "content"])
def test_candidate_identity_rejects_mismatched_claims(
    tmp_path: Path, problem: str,
) -> None:
    archive, build_id, _ = create_candidate_archive(tmp_path)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    version = "5.8.0-rc.5"
    if problem == "version":
        version = "5.8.0-rc.4"
    elif problem == "sha256":
        digest = "0" * 64
    elif problem == "build_id":
        build_id = "other-build"
    else:
        archive.write_bytes(archive.read_bytes() + b"tampered")
    with pytest.raises(ReleaseCandidateError):
        verify_release_candidate(
            archive, version=version,
            expected_archive_sha256=digest, expected_build_id=build_id,
        )


def test_candidate_cli_writes_job_outputs_and_rejects_wrong_build(
    tmp_path: Path,
) -> None:
    archive, build_id, _ = create_candidate_archive(tmp_path)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    output = tmp_path / "github-output"
    script = Path(__file__).resolve().parents[1] / "scripts/check_release_candidate.py"
    common = [sys.executable, str(script), "--archive", str(archive),
              "--version", "5.8.0-rc.5", "--expected-archive-sha256", digest]
    good = subprocess.run(
        [*common, "--expected-build-id", build_id, "--github-output", str(output)],
        cwd=tmp_path, check=False, capture_output=True, text=True,
    )
    assert good.returncode == 0, good.stderr
    assert output.read_text(encoding="utf-8").splitlines() == [
        f"archive_sha256={digest}", f"build_id={build_id}",
    ]
    bad = subprocess.run(
        [*common, "--expected-build-id", "wrong-build"],
        cwd=tmp_path, check=False, capture_output=True, text=True,
    )
    assert bad.returncode == 75
    assert "RELEASE_CANDIDATE_BUILD_MISMATCH" in bad.stderr
