"""采集新版 L3 三场景原始证据声明；采集结果不代表产品通过。"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from auto_engineering.loop.event_store import SQLiteEventStore  # noqa: E402
from scripts.event_store_paths import project_event_store_path  # noqa: E402
from scripts.evidence_outputs import write_json_output  # noqa: E402
from scripts.installation_registry import probe_installed_plugin  # noqa: E402
from scripts.l3_core_scenarios import read_runtime_evidence  # noqa: E402
from scripts.l3_host_output import claude_attempt_digest  # noqa: E402
from scripts.l3_product_scenarios import validate_l3_product_sources  # noqa: E402
from scripts.l3_scenario_binding import event_stream_sha256  # noqa: E402
from scripts.product_acceptance import _read_candidate_build_info  # noqa: E402


class L3ScenarioCollectionError(ValueError):
    """三场景原始来源缺失或不一致。"""


def _output_claim(root: Path, path: Path, *, host: str) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise L3ScenarioCollectionError("L3_HOST_OUTPUT_MISSING")
    try:
        relative = path.resolve().relative_to(root).as_posix()
        raw = path.read_bytes()
    except (OSError, ValueError) as exc:
        raise L3ScenarioCollectionError("L3_HOST_OUTPUT_PATH_INVALID") from exc
    if not raw:
        raise L3ScenarioCollectionError("L3_HOST_OUTPUT_MISSING")
    claim: dict[str, Any] = {
        "path": relative,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "source": "codex-cli-jsonl" if host == "codex" else "claude-cli-stream",
    }
    if host == "claude-code":
        claim["attempt_sha256"] = claude_attempt_digest(root / relative)
    return claim


def collect_l3_scenarios(
    *,
    archive: Path,
    host: str,
    roots: dict[str, Path],
    normal_output: Path,
    structure_output: Path,
    output: Path,
) -> dict[str, Any]:
    """从原始项目与已安装插件构建内容寻址的三场景声明。"""

    expected = {"normal", "structure_rejection", "controlled_recovery"}
    if host not in {"codex", "claude-code"} or set(roots) != expected:
        raise L3ScenarioCollectionError("L3_SCENARIOS_INCOMPLETE")
    try:
        candidate = _read_candidate_build_info(archive)
        with archive.open("rb") as stream:
            archive_digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except (OSError, ValueError) as exc:
        raise L3ScenarioCollectionError(str(exc)) from exc
    scenarios: dict[str, dict[str, Any]] = {}
    try:
        for name in ("normal", "structure_rejection", "controlled_recovery"):
            root = roots[name].resolve()
            design = root / "design.md"
            if design.is_symlink() or not design.is_file():
                raise L3ScenarioCollectionError("L3_DESIGN_PATH_INVALID")
            design_digest = hashlib.sha256(design.read_bytes()).hexdigest()
            with SQLiteEventStore(project_event_store_path(root), read_only=True) as store:
                threads = store.thread_ids()
                if len(threads) != 1:
                    raise L3ScenarioCollectionError("L3_SCENARIO_THREAD_MISMATCH")
                stream_digest = event_stream_sha256(store.load_stream(threads[0]))
            runtime = read_runtime_evidence(root, candidate)
            if name == "controlled_recovery":
                chain = runtime.get("run_chain")
                if not isinstance(chain, dict):
                    raise L3ScenarioCollectionError("L3_RECOVERY_RUN_CHAIN_MISSING")
                paths = [root / relative for relative in chain["host_outputs"]]
            else:
                paths = [normal_output if name == "normal" else structure_output]
            scenarios[name] = {
                "root": str(root),
                "thread_id": threads[0],
                "event_stream_sha256": stream_digest,
                "runtime_evidence": runtime,
                "design_path": "design.md",
                "design_sha256": design_digest,
                "host_outputs": [
                    _output_claim(root, path, host=host) for path in paths
                ],
            }
        registry = probe_installed_plugin(
            host,
            expected_build_id=candidate["build_id"],
            expected_content_sha256=candidate["content_sha256"],
        )
        manifest: dict[str, Any] = {
            "schema_version": "1.4",
            "host": host,
            "build_id": candidate["build_id"],
            "archive_sha256": archive_digest,
            "installation_registry": registry,
            "scenarios": scenarios,
        }
        validate_l3_product_sources(manifest, archive=archive)
        write_json_output(output, manifest)
    except L3ScenarioCollectionError:
        raise
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise L3ScenarioCollectionError(str(exc)) from exc
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--host", choices=("codex", "claude-code"), required=True)
    parser.add_argument("--normal-root", type=Path, required=True)
    parser.add_argument("--structure-root", type=Path, required=True)
    parser.add_argument("--recovery-root", type=Path, required=True)
    parser.add_argument("--normal-host-output", type=Path, required=True)
    parser.add_argument("--structure-host-output", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        collect_l3_scenarios(
            archive=args.archive,
            host=args.host,
            roots={
                "normal": args.normal_root,
                "structure_rejection": args.structure_root,
                "controlled_recovery": args.recovery_root,
            },
            normal_output=args.normal_host_output,
            structure_output=args.structure_host_output,
            output=args.output,
        )
    except L3ScenarioCollectionError as exc:
        parser.exit(75, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
