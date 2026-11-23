"""Claude 原生 stream-json usage 事实回归。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from auto_engineering.host.attempt_manifest import (
    attempt_manifest_path,
    finish_attempt,
    start_attempt,
)
from auto_engineering.host.usage_attestation import (
    HostUsageAttestationError,
    read_claude_stream_usage,
)


def test_reads_last_complete_claude_result_usage(tmp_path: Path) -> None:
    stream = tmp_path / "claude.stream.jsonl"
    stream.write_text(
        "\n".join(
            [
                json.dumps({"type": "assistant", "usage": {"input_tokens": 1}}),
                json.dumps({
                    "type": "result",
                    "total_cost_usd": 0.25,
                    "usage": {
                        "input_tokens": 12,
                        "cache_read_input_tokens": 30,
                        "cache_creation_input_tokens": 4,
                        "output_tokens": 5,
                    },
                }),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    usage = read_claude_stream_usage(stream)

    assert usage.cost_usd == 0.25
    assert usage.input_tokens == 12
    assert usage.cache_read_tokens == 30
    assert usage.cache_write_tokens == 4
    assert usage.output_tokens == 5


def test_sums_cost_of_each_resumed_claude_process(tmp_path: Path) -> None:
    stream = tmp_path / "claude.stream.jsonl"
    stream.write_text(
        "\n".join(
            json.dumps({
                "type": "result",
                "total_cost_usd": cost,
                "usage": {
                    "input_tokens": 12,
                    "cache_read_input_tokens": 30,
                    "cache_creation_input_tokens": 4,
                    "output_tokens": 5,
                },
            })
            for cost in (0.25, 0.5)
        ) + "\n",
        encoding="utf-8",
    )

    usage = read_claude_stream_usage(stream)

    assert usage.cost_usd == 0.75
    assert usage.input_tokens == 24
    assert usage.output_tokens == 10


def test_rejects_resumed_attempt_without_native_result(tmp_path: Path) -> None:
    stream = tmp_path / "claude.stream.jsonl"
    first = json.dumps({
        "type": "result",
        "total_cost_usd": 0.25,
        "usage": {
            "input_tokens": 12,
            "cache_read_input_tokens": 30,
            "cache_creation_input_tokens": 4,
            "output_tokens": 5,
        },
    }).encode() + b"\n"
    second = json.dumps({"type": "assistant"}).encode() + b"\n"
    stream.write_bytes(first + second)
    manifest = tmp_path / "claude.stream.jsonl.attempts.json"
    manifest.write_text(json.dumps({
        "schema_version": "1.0",
        "output_bytes": len(first + second),
        "output_sha256": hashlib.sha256(first + second).hexdigest(),
        "attempts": [
            {
                "index": index,
                "state": "finished",
                "start": start,
                "end": start + len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "exit_code": 0,
            }
            for index, (start, raw) in enumerate(((0, first), (len(first), second)))
        ],
    }), encoding="utf-8")

    with pytest.raises(HostUsageAttestationError, match="CLAUDE_ATTEMPT_RESULT_MISSING"):
        read_claude_stream_usage(stream, attempt_manifest_path=manifest)


@pytest.mark.parametrize("second_result_count", [0, 1, 2])
def test_manifest_binds_one_result_per_claude_invocation(
    tmp_path: Path, second_result_count: int,
) -> None:
    stream = tmp_path / "claude.stream.jsonl"
    stream.write_bytes(b"")
    result = json.dumps({
        "type": "result",
        "total_cost_usd": 0.25,
        "usage": {
            "input_tokens": 2,
            "cache_read_input_tokens": 1,
            "cache_creation_input_tokens": 0,
            "output_tokens": 3,
        },
    }).encode() + b"\n"
    start_attempt(stream, index=0)
    stream.write_bytes(result)
    finish_attempt(stream, index=0, exit_code=0)
    start_attempt(stream, index=1)
    stream.write_bytes(result + result * second_result_count)
    finish_attempt(stream, index=1, exit_code=1)

    if second_result_count == 1:
        usage = read_claude_stream_usage(
            stream, attempt_manifest_path=attempt_manifest_path(stream),
        )
        assert usage.cost_usd == 0.5
        assert usage.input_tokens == 4
    else:
        code = (
            "CLAUDE_ATTEMPT_RESULT_MISSING"
            if second_result_count == 0 else "CLAUDE_ATTEMPT_RESULT_MULTIPLE"
        )
        with pytest.raises(HostUsageAttestationError, match=code):
            read_claude_stream_usage(
                stream, attempt_manifest_path=attempt_manifest_path(stream),
            )


def test_rejects_incomplete_result_after_complete_attempt(tmp_path: Path) -> None:
    stream = tmp_path / "claude.stream.jsonl"
    complete = {
        "type": "result",
        "total_cost_usd": 0.25,
        "usage": {
            "input_tokens": 12,
            "cache_read_input_tokens": 30,
            "cache_creation_input_tokens": 4,
            "output_tokens": 5,
        },
    }
    stream.write_text(
        json.dumps(complete) + "\n" + json.dumps({"type": "result"}) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(HostUsageAttestationError, match="CLAUDE_COST_EVIDENCE_MISSING"):
        read_claude_stream_usage(stream)


def test_rejects_truncated_line_after_complete_attempt(tmp_path: Path) -> None:
    stream = tmp_path / "claude.stream.jsonl"
    stream.write_text(
        json.dumps({
            "type": "result",
            "total_cost_usd": 0.25,
            "usage": {
                "input_tokens": 12,
                "cache_read_input_tokens": 30,
                "cache_creation_input_tokens": 4,
                "output_tokens": 5,
            },
        }) + '\n{"type":"result","total_cost_usd":',
        encoding="utf-8",
    )

    with pytest.raises(HostUsageAttestationError, match="CLAUDE_COST_EVIDENCE_MISSING"):
        read_claude_stream_usage(stream)


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "result", "total_cost_usd": 0.25},
        {
            "type": "result",
            "total_cost_usd": 0.25,
            "usage": {"input_tokens": 1, "output_tokens": 2},
        },
    ],
)
def test_rejects_missing_or_incomplete_cost_usage(
    tmp_path: Path, payload: dict,
) -> None:
    stream = tmp_path / "claude.stream.jsonl"
    stream.write_text(json.dumps(payload) + "\n", encoding="utf-8")

    with pytest.raises(HostUsageAttestationError, match="CLAUDE_COST_EVIDENCE_MISSING"):
        read_claude_stream_usage(stream)


def test_rejects_malformed_intermediate_lines_without_final_fact(
    tmp_path: Path,
) -> None:
    stream = tmp_path / "claude.stream.jsonl"
    stream.write_text(
        "not-json\n" + json.dumps({"type": "assistant"}) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(HostUsageAttestationError, match="CLAUDE_COST_EVIDENCE_MISSING"):
        read_claude_stream_usage(stream)
