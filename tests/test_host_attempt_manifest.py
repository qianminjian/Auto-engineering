"""宿主逐次尝试清单须保全原始字节与启动中的状态。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from auto_engineering.host import attempt_manifest


def test_records_each_attempt_before_launch_and_after_output(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    manifest = attempt_manifest.attempt_manifest_path(output)

    attempt_manifest.start_attempt(output, index=0)
    pending = json.loads(manifest.read_text(encoding="utf-8"))
    assert pending["attempts"] == [{"index": 0, "state": "started", "start": 0}]

    first = b'{"type":"result","total_cost_usd":0.25}\n'
    output.write_bytes(first)
    attempt_manifest.finish_attempt(output, index=0, exit_code=0)
    attempt_manifest.start_attempt(output, index=1)
    second = b'{"type":"result","total_cost_usd":0.5}\n'
    output.write_bytes(first + second)
    attempt_manifest.finish_attempt(output, index=1, exit_code=1)

    assert attempt_manifest.read_attempt_segments(output, manifest) == (first, second)
    finished = json.loads(manifest.read_text(encoding="utf-8"))
    assert [item["exit_code"] for item in finished["attempts"]] == [0, 1]


def test_refuses_next_attempt_while_previous_is_pending(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    attempt_manifest.start_attempt(output, index=0)

    with pytest.raises(attempt_manifest.AttemptManifestError):
        attempt_manifest.start_attempt(output, index=1)


def test_first_attempt_does_not_overwrite_existing_manifest(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    manifest = attempt_manifest.attempt_manifest_path(output)
    original = b'{"previous_run":"preserve"}\n'
    manifest.write_bytes(original)

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.start_attempt(output, index=0)

    assert manifest.read_bytes() == original


def test_finish_rejects_boolean_attempt_index(tmp_path: Path) -> None:
    output = tmp_path / "claude.stream.jsonl"
    output.write_bytes(b"")
    manifest = attempt_manifest.attempt_manifest_path(output)

    attempt_manifest.start_attempt(output, index=0)
    first = b"first attempt\n"
    output.write_bytes(first)
    attempt_manifest.finish_attempt(output, index=0, exit_code=0)

    attempt_manifest.start_attempt(output, index=1)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["attempts"][-1]["index"] = True
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    output.write_bytes(first + b"second attempt\n")

    with pytest.raises(
        attempt_manifest.AttemptManifestError,
        match="HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        attempt_manifest.finish_attempt(output, index=1, exit_code=0)
