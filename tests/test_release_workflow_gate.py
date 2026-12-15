"""正式验收来源未接入前，发布工作流必须在创建 Release 前失败。"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import yaml


def test_release_without_trusted_product_acceptance_fails_before_publication() -> None:
    workflow_path = Path(__file__).resolve().parents[1] / ".github/workflows/release.yml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["release"]["steps"]
    names = [step.get("name") for step in steps]
    gate_index = names.index("Require verified product acceptance")
    release_index = names.index("Create GitHub Release")
    assert names.index("Verify candidate SHA-256") < gate_index < release_index
    gate = steps[gate_index]
    assert "if" not in gate
    result = subprocess.run(
        ["bash", "-e", "-c", gate["run"]],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "PRODUCT_ACCEPTANCE_EVIDENCE_MISSING" in result.stderr


def test_release_uses_verified_job_archive_bytes() -> None:
    workflow_path = Path(__file__).resolve().parents[1] / ".github/workflows/release.yml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assert jobs["release"]["needs"] == "verify"
    verify_steps = jobs["verify"]["steps"]
    release_steps = jobs["release"]["steps"]
    verify_names = [step.get("name") for step in verify_steps]
    release_names = [step.get("name") for step in release_steps]
    assert verify_names.index("Full quality gate") < verify_names.index(
        "Create plugin tarball",
    ) < verify_names.index("Upload candidate archive")
    assert "Create plugin tarball" not in release_names
    assert release_names.index("Download candidate archive") < release_names.index(
        "Verify candidate SHA-256",
    ) < release_names.index("Verify candidate Build identity") < release_names.index(
        "Validate Claude Code archive",
    )
    uploaded = verify_steps[verify_names.index("Upload candidate archive")]
    downloaded = release_steps[release_names.index("Download candidate archive")]
    assert uploaded["with"]["name"] == downloaded["with"]["name"]
    assert uploaded["with"]["if-no-files-found"] == "error"
    assert jobs["verify"]["outputs"]["archive_sha256"]
    assert jobs["verify"]["outputs"]["build_id"]
    digest_check = release_steps[release_names.index("Verify candidate SHA-256")]
    assert "needs.verify.outputs.archive_sha256" in digest_check["env"]["EXPECTED_SHA256"]
    assert "shasum -a 256" in digest_check["run"]
    identity_check = release_steps[release_names.index("Verify candidate Build identity")]
    assert "needs.verify.outputs.build_id" in identity_check["env"]["EXPECTED_BUILD_ID"]
    assert "--expected-build-id" in identity_check["run"]


def test_release_candidate_digest_check_rejects_changed_archive(
    tmp_path: Path,
) -> None:
    workflow_path = Path(__file__).resolve().parents[1] / ".github/workflows/release.yml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["release"]["steps"]
    check = next(step for step in steps if step.get("name") == "Verify candidate SHA-256")
    script = check["run"].replace("${{ needs.verify.outputs.version }}", "test")
    archive = tmp_path / "release/auto-engineering-vtest.tar.gz"
    archive.parent.mkdir()
    archive.write_bytes(b"candidate")
    expected = hashlib.sha256(b"candidate").hexdigest()
    for content, should_pass in ((b"candidate", True), (b"changed", False)):
        archive.write_bytes(content)
        result = subprocess.run(
            ["bash", "-e", "-c", script], cwd=tmp_path,
            env={"PATH": "/usr/bin:/bin", "EXPECTED_SHA256": expected},
            check=False, capture_output=True, text=True,
        )
        assert (result.returncode == 0) is should_pass


def test_release_requires_tag_at_candidate_commit(tmp_path: Path) -> None:
    workflow_path = Path(__file__).resolve().parents[1] / ".github/workflows/release.yml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    verify = workflow["jobs"]["verify"]
    release = workflow["jobs"]["release"]
    assert verify["outputs"]["source_sha"]
    steps = verify["steps"]
    source_step = next(
        step for step in steps if step.get("name") == "Verify release tag and source commit"
    )
    assert "git rev-parse" in source_step["run"]
    assert "fetch-depth" in steps[0]["with"]
    release_names = [step.get("name") for step in release["steps"]]
    assert release_names.index("Verify checkout source commit") < release_names.index(
        "Download candidate archive",
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    source = tmp_path / "source.txt"
    source.write_text("first", encoding="utf-8")
    subprocess.run(["git", "add", "source.txt"], cwd=tmp_path, check=True)
    commit = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
              "commit", "-qm", "first"]
    subprocess.run(commit, cwd=tmp_path, check=True)
    output = tmp_path / "github-output"
    env = {**os.environ, "VERSION": "5.8.0", "GITHUB_OUTPUT": str(output)}

    def run_gate() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-e", "-c", source_step["run"]],
            cwd=tmp_path, env=env, capture_output=True, text=True, check=False,
        )

    assert run_gate().returncode != 0
    subprocess.run(["git", "tag", "v5.8.0"], cwd=tmp_path, check=True)
    assert run_gate().returncode == 0
    assert "source_sha=" in output.read_text(encoding="utf-8")
    source.write_text("second", encoding="utf-8")
    subprocess.run(["git", "add", "source.txt"], cwd=tmp_path, check=True)
    subprocess.run(commit, cwd=tmp_path, check=True)
    assert run_gate().returncode != 0
