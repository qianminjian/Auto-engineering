"""Project Setup Gate 的有界、项目内文件快照。"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from auto_engineering.project_profile.models import ProjectProfile
from auto_engineering.utils.project_files import (
    PROJECT_SCAN_SKIP_DIRS,
    iter_project_files,
)


class ProjectSetupSnapshotOwner(Protocol):
    project_root: Path


def project_setup_snapshot_files(
    owner: ProjectSetupSnapshotOwner,
    profile: ProjectProfile,
) -> list[str]:
    """为 setup Gate 构造有界、项目内的确定性文件快照。"""
    excluded = PROJECT_SCAN_SKIP_DIRS
    root = owner.project_root.resolve()
    selected: set[str] = set()
    for evidence in profile.evidence:
        candidate = owner.project_root / evidence.source
        if (
            candidate.is_file()
            and not excluded.intersection(Path(evidence.source).parts)
            and not any(
                part.endswith((".egg-info", ".dist-info"))
                for part in Path(evidence.source).parts
            )
            and candidate.resolve().is_relative_to(root)
        ):
            selected.add(candidate.relative_to(owner.project_root).as_posix())
    for root_name in (*profile.source_roots, *profile.test_roots):
        source_root = owner.project_root / root_name
        if not source_root.is_dir() or not source_root.resolve().is_relative_to(root):
            continue
        for candidate in iter_project_files(source_root, skip_dirs=excluded):
            if not candidate.is_symlink():
                selected.add(candidate.relative_to(root).as_posix())
                if len(selected) > 10_000:
                    raise ValueError("PROJECT_SETUP_SNAPSHOT_TOO_LARGE: 超过 10000 个文件")
    if not selected:
        raise ValueError("PROJECT_SETUP_SNAPSHOT_EMPTY: 无可验证项目文件")
    return sorted(selected)


__all__ = ["ProjectSetupSnapshotOwner", "project_setup_snapshot_files"]
