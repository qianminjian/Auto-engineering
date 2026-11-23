"""Write product evidence files without replacing prior runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def prepare_evidence_output_paths(
    output: Path,
    evidence_output: Path,
) -> tuple[Path, Path]:
    """Resolve new output paths and reject collisions or existing files."""

    if output.is_symlink() or evidence_output.is_symlink():
        raise FileExistsError("EVIDENCE_OUTPUT_SYMLINK")
    resolved_output = output.resolve()
    resolved_evidence = evidence_output.resolve()
    if resolved_output == resolved_evidence:
        raise ValueError("EVIDENCE_OUTPUT_PATH_COLLISION")
    for path in (resolved_output, resolved_evidence):
        if path.exists() or path.is_symlink():
            raise FileExistsError(path)
    return resolved_output, resolved_evidence


def write_json_output(path: Path, payload: dict[str, Any]) -> None:
    """Create one JSON output exclusively so a prior run is never replaced."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))
        stream.write("\n")
