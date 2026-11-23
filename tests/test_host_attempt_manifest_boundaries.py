"""Attempt manifest 的输入校验、原子写与损坏检测边界。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import IO, Any, cast

import pytest

from auto_engineering.host import attempt_manifest


@pytest.mark.parametrize("index", [-1, True, 1.5])
def test_start_rejects_invalid_attempt_index(tmp_path: Path, index: object) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.start_attempt(output, index=cast(int, index))


def test_start_rejects_nonempty_output_for_first_attempt(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"unowned output")

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.start_attempt(output, index=0)


def test_start_refuses_symlink_manifest_without_changing_target(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    target = tmp_path / "preserved.json"
    original = b'{"keep":true}\n'
    target.write_bytes(original)
    manifest = attempt_manifest.attempt_manifest_path(output)
    manifest.symlink_to(target)

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.start_attempt(output, index=0)

    assert target.read_bytes() == original
    assert manifest.is_symlink()


def test_finish_rejects_changed_output_prefix(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    manifest = attempt_manifest.attempt_manifest_path(output)
    attempt_manifest.start_attempt(output, index=0)
    output.write_bytes(b"original")
    attempt_manifest.finish_attempt(output, index=0, exit_code=0)
    attempt_manifest.start_attempt(output, index=1)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["output_sha256"] = "0" * 64
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    output.write_bytes(b"original plus second attempt")

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.finish_attempt(output, index=1, exit_code=0)


def test_read_rejects_output_bytes_not_covered_by_manifest(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    attempt_manifest.start_attempt(output, index=0)
    output.write_bytes(b"captured bytes")
    attempt_manifest.finish_attempt(output, index=0, exit_code=0)
    output.write_bytes(b"tampered bytes")

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.read_attempt_segments(
            output, attempt_manifest.attempt_manifest_path(output)
        )


def test_manifest_write_failure_keeps_previous_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    manifest = attempt_manifest.attempt_manifest_path(output)
    attempt_manifest.start_attempt(output, index=0)
    output.write_bytes(b"captured bytes")
    original = manifest.read_bytes()

    def fail_replace(_source: str, _destination: Path) -> None:
        raise OSError("simulated atomic replace failure")

    monkeypatch.setattr(attempt_manifest.os, "replace", fail_replace)
    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_WRITE_FAILED",
    ):
        attempt_manifest.finish_attempt(output, index=0, exit_code=1)

    assert manifest.read_bytes() == original
    assert not list(tmp_path.glob(f".{manifest.name}.*.tmp"))


def test_start_reports_missing_output(tmp_path: Path) -> None:
    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.start_attempt(tmp_path / "missing.jsonl", index=0)


def test_start_reports_missing_manifest_for_later_attempt(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_MISSING",
    ):
        attempt_manifest.start_attempt(output, index=1)


def test_start_rejects_attempt_index_that_skips_a_manifest_entry(
    tmp_path: Path,
) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    attempt_manifest.start_attempt(output, index=0)
    output.write_bytes(b"first attempt")
    attempt_manifest.finish_attempt(output, index=0, exit_code=0)

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.start_attempt(output, index=2)


def test_start_maps_manifest_open_failure_to_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    manifest = attempt_manifest.attempt_manifest_path(output)
    original_open = Path.open

    def fail_manifest_open(
        path: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> IO[Any]:
        if path == manifest:
            raise PermissionError("simulated permission failure")
        return original_open(path, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(Path, "open", fail_manifest_open)

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_WRITE_FAILED",
    ):
        attempt_manifest.start_attempt(output, index=0)


@pytest.mark.parametrize("exit_code", [-1, True, 1.5])
def test_finish_rejects_invalid_exit_code(tmp_path: Path, exit_code: object) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    attempt_manifest.start_attempt(output, index=0)

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.finish_attempt(
            output, index=0, exit_code=cast(int, exit_code)
        )


def test_read_reports_missing_manifest(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_MISSING",
    ):
        attempt_manifest.read_attempt_segments(
            output, attempt_manifest.attempt_manifest_path(output)
        )


def test_read_rejects_empty_attempt_list(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"captured bytes")
    manifest = attempt_manifest.attempt_manifest_path(output)
    manifest.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "output_bytes": len(output.read_bytes()),
                "output_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "attempts": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.read_attempt_segments(output, manifest)


def test_read_rejects_segment_digest_mismatch(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    attempt_manifest.start_attempt(output, index=0)
    output.write_bytes(b"captured bytes")
    attempt_manifest.finish_attempt(output, index=0, exit_code=0)
    manifest = attempt_manifest.attempt_manifest_path(output)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["attempts"][0]["sha256"] = "0" * 64
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.read_attempt_segments(output, manifest)


def test_cli_returns_stable_failure_code_for_invalid_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"existing bytes")

    with pytest.raises(SystemExit) as error:
        attempt_manifest.main(["start", "--output", str(output), "--index", "0"])

    assert error.value.code == 75
    assert "HOST_ATTEMPT_MANIFEST_INVALID" in capsys.readouterr().err


def test_cli_starts_first_attempt(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")

    assert attempt_manifest.main(
        ["start", "--output", str(output), "--index", "0"]
    ) == 0
    assert attempt_manifest.attempt_manifest_path(output).exists()
