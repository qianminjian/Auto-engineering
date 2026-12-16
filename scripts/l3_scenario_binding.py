"""新版 L3 场景在逐根验收前的来源绑定检查。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import tarfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any

from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent
from scripts.event_store_paths import EventStorePathError, project_event_store_path


class L3ScenarioBindingError(ValueError):
    """场景身份、项目根或设计原文不能可信绑定。"""


_SCENARIOS = frozenset({"normal", "structure_rejection", "controlled_recovery"})
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def event_stream_sha256(events: Iterable[LoopEvent]) -> str:
    """按已提交顺序绑定完整事件，不受 SQLite 文件布局和 WAL 合并影响。"""
    digest = hashlib.sha256()
    for event in events:
        raw = json.dumps(
            event.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        digest.update(raw + b"\n")
    return digest.hexdigest()


def has_nested_project_roots(roots: Iterable[Path]) -> bool:
    """检查已归一化的项目根是否嵌套；重复根由调用方单独报错。"""
    unique = set(roots)
    return any(parent in unique for root in unique for parent in root.parents)


def fixed_l3_design_digests(archive: Path) -> dict[str, str]:
    """从当前候选归档读取两份固定设计的原始摘要。"""

    filenames = {
        "normal": "l3_canary_design.md",
        "controlled_recovery": "l3_canary_design.md",
        "structure_rejection": "l3_structure_rejection_design.md",
    }
    paths = {
        name: f"tests/fixtures/golden/{filename}"
        for name, filename in filenames.items()
    }
    digests: dict[str, str] = {}
    try:
        with tarfile.open(archive, "r:gz") as package:
            for name, path in paths.items():
                members = [item for item in package.getmembers() if item.name == path]
                if len(members) != 1 or not members[0].isfile() or members[0].size > 1_000_000:
                    raise L3ScenarioBindingError("L3_FIXED_DESIGN_MISSING")
                source = package.extractfile(members[0])
                if source is None:
                    raise L3ScenarioBindingError("L3_FIXED_DESIGN_MISSING")
                raw = source.read(1_000_001)
                if len(raw) != members[0].size:
                    raise L3ScenarioBindingError("L3_FIXED_DESIGN_INVALID")
                digests[name] = hashlib.sha256(raw).hexdigest()
    except (OSError, tarfile.TarError) as exc:
        raise L3ScenarioBindingError("L3_FIXED_DESIGN_UNREADABLE") from exc
    return digests


def _git_root(path: Path) -> Path:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            check=False, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise L3ScenarioBindingError("L3_GIT_ROOT_UNVERIFIABLE") from exc
    if result.returncode != 0:
        raise L3ScenarioBindingError("L3_GIT_ROOT_INVALID")
    return Path(result.stdout.strip()).resolve()


def validate_l3_bindings(
    manifest: dict[str, Any],
    *,
    expected_host: str,
    expected_build_id: str,
    expected_archive_sha256: str,
    expected_design_sha256: dict[str, str],
) -> dict[str, Path]:
    """核对三场景输入来源；通过后仍须逐根重验原始运行事实。"""

    if (
        manifest.get("schema_version") != "1.4"
        or manifest.get("host") != expected_host
        or manifest.get("build_id") != expected_build_id
        or manifest.get("archive_sha256") != expected_archive_sha256
        or not _SHA256.fullmatch(expected_archive_sha256)
    ):
        raise L3ScenarioBindingError("L3_CANDIDATE_BINDING_MISMATCH")
    scenarios = manifest.get("scenarios")
    if not isinstance(scenarios, dict) or set(scenarios) != _SCENARIOS:
        raise L3ScenarioBindingError("L3_SCENARIOS_INCOMPLETE")
    if (
        set(expected_design_sha256) != _SCENARIOS
        or any(not isinstance(value, str) or not _SHA256.fullmatch(value)
               for value in expected_design_sha256.values())
    ):
        raise L3ScenarioBindingError("L3_FIXED_DESIGNS_INVALID")

    roots: dict[str, Path] = {}
    thread_ids: set[str] = set()
    for name in _SCENARIOS:
        item = scenarios[name]
        if not isinstance(item, dict):
            raise L3ScenarioBindingError("L3_SCENARIO_INVALID")
        raw_root = item.get("root")
        thread_id = item.get("thread_id")
        design_path = item.get("design_path")
        design_digest = item.get("design_sha256")
        if (
            not isinstance(raw_root, str) or not raw_root
            or not isinstance(thread_id, str) or not thread_id
            or not isinstance(design_path, str) or not design_path
            or not isinstance(design_digest, str)
            or not _SHA256.fullmatch(design_digest)
        ):
            raise L3ScenarioBindingError("L3_SCENARIO_INVALID")
        root = Path(raw_root)
        if not root.is_absolute() or not root.is_dir() or root != root.resolve():
            raise L3ScenarioBindingError("L3_SCENARIO_ROOT_INVALID")
        if _git_root(root) != root:
            raise L3ScenarioBindingError("L3_SCENARIO_GIT_ROOT_MISMATCH")
        try:
            database = project_event_store_path(root)
            with SQLiteEventStore(database, read_only=True) as event_store:
                observed_threads = event_store.thread_ids()
                stream = (
                    event_store.load_stream(thread_id)
                    if observed_threads == [thread_id]
                    else []
                )
        except (EventStorePathError, OSError, sqlite3.Error, ValueError) as exc:
            raise L3ScenarioBindingError("L3_SCENARIO_EVENT_STORE_INVALID") from exc
        if not stream or stream[0].event_type.value != "LoopInitialized":
            raise L3ScenarioBindingError("L3_SCENARIO_THREAD_MISMATCH")
        relative = PurePosixPath(design_path)
        if (
            relative.is_absolute() or ".." in relative.parts
            or "\\" in design_path or relative.as_posix() != design_path
        ):
            raise L3ScenarioBindingError("L3_DESIGN_PATH_INVALID")
        design = root / design_path
        if not design.is_file() or design.is_symlink() or not design.resolve().is_relative_to(root):
            raise L3ScenarioBindingError("L3_DESIGN_PATH_INVALID")
        try:
            actual_digest = hashlib.sha256(design.read_bytes()).hexdigest()
        except OSError as exc:
            raise L3ScenarioBindingError("L3_DESIGN_UNREADABLE") from exc
        if actual_digest != design_digest or actual_digest != expected_design_sha256[name]:
            raise L3ScenarioBindingError("L3_DESIGN_DIGEST_MISMATCH")
        if root in roots.values() or thread_id in thread_ids:
            raise L3ScenarioBindingError("L3_SCENARIO_IDENTITY_REUSED")
        roots[name] = root
        thread_ids.add(thread_id)
    if has_nested_project_roots(roots.values()):
        raise L3ScenarioBindingError("L3_ROOT_OVERLAP")
    return roots
