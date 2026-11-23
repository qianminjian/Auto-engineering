"""宿主逐次尝试与汇总原始输出的字节绑定。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any


class AttemptManifestError(ValueError):
    """逐次尝试清单缺失或与原始输出不一致。"""


def attempt_manifest_path(output: Path) -> Path:
    return Path(f"{output}.attempts.json")


def _integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _write_manifest(
    path: Path,
    payload: dict[str, Any],
    *,
    exclusive: bool = False,
) -> None:
    if path.is_symlink():
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
    encoded = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if exclusive:
        try:
            with path.open("x", encoding="utf-8") as stream:
                stream.write(encoded.decode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError as exc:
            raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID") from exc
        except OSError as exc:
            raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_WRITE_FAILED") from exc
        return
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, path)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)
    except OSError as exc:
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_WRITE_FAILED") from exc


def start_attempt(output: Path, *, index: int) -> None:
    """宿主启动前先持久化 pending 事实。"""

    if not _integer(index):
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
    path = attempt_manifest_path(output)
    try:
        raw = output.read_bytes()
    except OSError as exc:
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID") from exc
    if index == 0:
        if raw:
            raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
        manifest: dict[str, Any] = {
            "schema_version": "1.0",
            "output_bytes": 0,
            "output_sha256": hashlib.sha256(raw).hexdigest(),
            "attempts": [],
        }
    else:
        read_attempt_segments(output, path)
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID") from exc
        if len(manifest["attempts"]) != index:
            raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
    manifest["attempts"].append({"index": index, "state": "started", "start": len(raw)})
    _write_manifest(path, manifest, exclusive=index == 0)


def finish_attempt(output: Path, *, index: int, exit_code: int) -> None:
    """宿主输出追加后，将 pending 条目绑定到准确的原始字节。"""

    if not _integer(index) or not _integer(exit_code):
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
    path = attempt_manifest_path(output)
    try:
        raw = output.read_bytes()
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != "1.0"
        or not isinstance(manifest.get("attempts"), list)
        or len(manifest["attempts"]) != index + 1
        or not isinstance(manifest["attempts"][-1], dict)
    ):
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
    pending = manifest["attempts"][-1]
    start = pending.get("start")
    if (
        not _integer(pending.get("index"))
        or pending.get("index") != index
        or pending.get("state") != "started"
        or not isinstance(start, int)
        or isinstance(start, bool)
        or start < 0
        or start > len(raw)
        or manifest.get("output_bytes") != start
        or manifest.get("output_sha256") != hashlib.sha256(raw[:start]).hexdigest()
    ):
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
    segment = raw[start:]
    manifest["attempts"][-1] = {
        "index": index,
        "state": "finished",
        "start": start,
        "end": len(raw),
        "sha256": hashlib.sha256(segment).hexdigest(),
        "exit_code": exit_code,
    }
    manifest["output_bytes"] = len(raw)
    manifest["output_sha256"] = hashlib.sha256(raw).hexdigest()
    _write_manifest(path, manifest)


def read_attempt_segments(output: Path, manifest_path: Path) -> tuple[bytes, ...]:
    """校验清单覆盖原始输出的每个字节，返回各次尝试的原始片段。"""

    try:
        raw = output.read_bytes()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_MISSING") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID") from exc
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"schema_version", "output_bytes", "output_sha256", "attempts"}
        or manifest["schema_version"] != "1.0"
        or not _integer(manifest["output_bytes"])
        or manifest["output_bytes"] != len(raw)
        or not _digest(manifest["output_sha256"])
        or manifest["output_sha256"] != hashlib.sha256(raw).hexdigest()
        or not isinstance(manifest["attempts"], list)
        or not manifest["attempts"]
    ):
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
    position = 0
    segments: list[bytes] = []
    for index, attempt in enumerate(manifest["attempts"]):
        if (
            not isinstance(attempt, dict)
            or set(attempt) != {"index", "state", "start", "end", "sha256", "exit_code"}
            or not _integer(attempt["index"])
            or attempt["index"] != index
            or attempt["state"] != "finished"
            or not _integer(attempt["start"])
            or attempt["start"] != position
            or not _integer(attempt["end"])
            or attempt["end"] < position
            or attempt["end"] > len(raw)
            or not _digest(attempt["sha256"])
            or not _integer(attempt["exit_code"])
        ):
            raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
        segment = raw[position:attempt["end"]]
        if hashlib.sha256(segment).hexdigest() != attempt["sha256"]:
            raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
        segments.append(segment)
        position = attempt["end"]
    if position != len(raw):
        raise AttemptManifestError("HOST_ATTEMPT_MANIFEST_INVALID")
    return tuple(segments)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="operation", required=True)
    for name in ("start", "finish"):
        command = subcommands.add_parser(name)
        command.add_argument("--output", type=Path, required=True)
        command.add_argument("--index", type=int, required=True)
        if name == "finish":
            command.add_argument("--exit-code", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        if args.operation == "start":
            start_attempt(args.output, index=args.index)
        else:
            finish_attempt(args.output, index=args.index, exit_code=args.exit_code)
    except AttemptManifestError as exc:
        parser.exit(75, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "AttemptManifestError",
    "attempt_manifest_path",
    "finish_attempt",
    "read_attempt_segments",
    "start_attempt",
]
