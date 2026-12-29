"""新版 L3 三场景的 Core 事实预核验；不签发产品 L3 结论。"""

from __future__ import annotations

import hashlib
import sqlite3
import tarfile
from pathlib import Path
from typing import Any

from auto_engineering.host.run_chain_validation import validate_two_run_event_binding
from auto_engineering.loop.event_store import SQLiteEventStore
from scripts.collect_product_evidence import (
    EvidenceCollectionError,
    _read_canary_evidence,
    _read_project_start_evidence,
    _read_runtime_preflight,
    _unexpected_stop_report_count,
)
from scripts.event_store_paths import project_event_store_path
from scripts.l3_host_output import (
    L3HostOutputError,
    validate_l3_host_outputs,
    validate_worker_launch_provenance,
)
from scripts.l3_scenario_binding import (
    L3ScenarioBindingError,
    event_stream_sha256,
    fixed_l3_design_digests,
    validate_l3_bindings,
)
from scripts.l3_structure_rejection import (
    L3StructureRejectionError,
    validate_structure_rejection,
)
from scripts.product_acceptance import (
    ProductAcceptanceError,
    _read_candidate_build_info,
    _validate_canary_event_store,
    _validate_canary_worker_observations,
)


class L3CoreScenarioError(ValueError):
    """三场景 Core 来源或运行事实不足。"""


def _archive_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_sdist(root: Path) -> None:
    """直接检查归档成员，避免嵌套 tests 目录被 Hatchling 的 include 误收。"""
    dist = root / "dist"
    forbidden = {".ae-state", ".ae-runtime", "_scratch", ".venv", "dist", "build", "__pycache__"}
    if dist.is_symlink() or not dist.is_dir():
        raise L3CoreScenarioError("L3_SDIST_MISSING")
    try:
        archives = list(dist.glob("*.tar.gz"))
        if len(archives) != 1 or archives[0].is_symlink() or not archives[0].is_file():
            raise L3CoreScenarioError("L3_SDIST_INVALID")
        required = {"pyproject.toml", "src/canary_math/counter.py"}
        with tarfile.open(archives[0], "r:gz") as package:
            for member in package:
                path = Path(member.name)
                if (
                    path.is_absolute() or ".." in path.parts or "\\" in member.name
                    or forbidden.intersection(path.parts)
                    or not (member.isfile() or member.isdir())
                ):
                    raise L3CoreScenarioError("L3_SDIST_UNSAFE_MEMBER")
                if member.isfile() and member.size > 0 and len(path.parts) > 1:
                    required.discard("/".join(path.parts[1:]))
        if required:
            raise L3CoreScenarioError("L3_SDIST_SOURCE_MISSING")
    except (OSError, EOFError, tarfile.TarError) as exc:
        raise L3CoreScenarioError("L3_SDIST_UNREADABLE") from exc


def _verify_terminal_canary(
    root: Path, *, build_id: str, host: str, normal: bool,
) -> dict[str, Any]:
    canary = _read_canary_evidence(
        root, build_id=build_id, host=host,
        profile="normal", reject_unexpected_stops=normal,
    )
    if canary["manual_protocol_repairs"] != 0:
        raise L3CoreScenarioError("L3_MANUAL_PROTOCOL_REPAIR")
    evidence = {
        "host": host,
        "canary": {**canary, "event_store_source": canary["source"]},
        "canary_source": canary,
    }
    _validate_canary_event_store(
        evidence, canary_root=root, profile="normal",
    )
    _validate_canary_worker_observations(
        evidence, canary_root=root, profile="normal",
    )
    _verify_sdist(root)
    return canary


def read_runtime_evidence(root: Path, candidate: dict[str, str]) -> dict[str, Any]:
    """绑定本次启动前的制品身份和适配器实际出具的运行回执。"""
    preflight = _read_runtime_preflight(
        root / ".ae-state/product-evidence/build-identity.json",
        project_root=root, candidate=candidate,
    )
    start = _read_project_start_evidence(root, runtime_preflight=preflight)
    return {"build_identity": preflight["source"], **start}


def validate_l3_core_scenarios(
    manifest: dict[str, Any], *, archive: Path,
) -> dict[str, str]:
    """逐根重算 Core 与 CLI 原始输出；产品安装及桌面 Hook 另行验收。"""

    try:
        candidate = _read_candidate_build_info(archive)
        archive_sha256 = _archive_digest(archive)
        host = manifest.get("host")
        if not isinstance(host, str) or host not in {"codex", "claude-code"}:
            raise L3CoreScenarioError("L3_HOST_INVALID")
        roots = validate_l3_bindings(
            manifest,
            expected_host=host,
            expected_build_id=candidate["build_id"],
            expected_archive_sha256=archive_sha256,
            expected_design_sha256=fixed_l3_design_digests(archive),
        )
        runtime: dict[str, dict[str, Any]] = {}
        for name in ("normal", "structure_rejection", "controlled_recovery"):
            root = roots[name]
            start = read_runtime_evidence(root, candidate)
            runtime[name] = start
            if name == "controlled_recovery" and not isinstance(
                start.get("run_chain"), dict
            ):
                raise L3CoreScenarioError("L3_RECOVERY_RUN_CHAIN_MISSING")
            if name != "controlled_recovery" and not isinstance(
                start.get("run_receipt"), dict
            ):
                raise L3CoreScenarioError("L3_RUN_RECEIPT_MISSING")
        validate_l3_host_outputs(
            manifest, roots=roots, expected_build_id=candidate["build_id"],
        )
        scenarios = manifest["scenarios"]
        negative = scenarios["structure_rejection"]
        validate_structure_rejection(
            roots["structure_rejection"],
            thread_id=negative["thread_id"],
            design_path=negative["design_path"],
            design_sha256=negative["design_sha256"],
            expected_build_id=candidate["build_id"],
        )
        normal_canary = _verify_terminal_canary(
            roots["normal"], build_id=candidate["build_id"],
            host=host, normal=True,
        )
        recovery_root = roots["controlled_recovery"]
        chain = runtime["controlled_recovery"]["run_chain"]
        if chain["thread_id"] != scenarios["controlled_recovery"]["thread_id"]:
            raise L3CoreScenarioError("L3_RECOVERY_THREAD_MISMATCH")
        validate_two_run_event_binding(recovery_root, chain)
        report = chain["first_stop_report"]
        if _unexpected_stop_report_count(
            recovery_root, expected_recovery_report=report["path"],
        ) != 0:
            raise L3CoreScenarioError("L3_RECOVERY_UNEXPECTED_STOP")
        with SQLiteEventStore(
            recovery_root / ".ae-state/events.db", read_only=True,
        ) as event_store:
            stream = event_store.load_stream(chain["thread_id"])
        original_actions = [
            event.to_dict()["payload"].get("action")
            for event in stream
            if event.event_type.value == "ActionIssued"
            and isinstance(event.to_dict()["payload"], dict)
            and isinstance(event.to_dict()["payload"].get("action"), dict)
            and event.to_dict()["payload"]["action"].get("message_id")
            == chain["action_message_id"]
        ]
        if (
            len(original_actions) != 1
            or original_actions[0].get("stage") != "architect"
            or not isinstance(original_actions[0].get("spawn"), dict)
        ):
            raise L3CoreScenarioError("L3_RECOVERY_ACTION_INVALID")
        recovery_canary = _verify_terminal_canary(
            recovery_root, build_id=candidate["build_id"],
            host=host, normal=False,
        )
        validate_worker_launch_provenance(
            manifest, roots=roots, host=host, normal_canary=normal_canary,
            recovery_canary=recovery_canary,
            recovery_action_id=chain["action_message_id"],
        )
        for name, root in roots.items():
            item = scenarios[name]
            with SQLiteEventStore(project_event_store_path(root), read_only=True) as store:
                actual = event_stream_sha256(store.load_stream(item["thread_id"]))
            if item.get("event_stream_sha256") != actual:
                raise L3CoreScenarioError("L3_EVENT_STREAM_MISMATCH")
            if item.get("runtime_evidence") != runtime[name]:
                raise L3CoreScenarioError("L3_RUNTIME_EVIDENCE_MISMATCH")
    except L3CoreScenarioError:
        raise
    except (
        L3ScenarioBindingError, L3StructureRejectionError,
        L3HostOutputError,
        EvidenceCollectionError, ProductAcceptanceError,
        OSError, ValueError, sqlite3.Error,
    ) as exc:
        raise L3CoreScenarioError(str(exc)) from exc
    return {
        "status": "core_scenarios_verified",
        "host": host,
        "build_id": candidate["build_id"],
        "archive_sha256": archive_sha256,
    }
