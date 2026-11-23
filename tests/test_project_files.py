from __future__ import annotations

from pathlib import Path

from auto_engineering.utils.project_files import (
    PROJECT_SCAN_SKIP_DIRS,
    iter_project_files,
)


def test_project_scan_prunes_python_build_metadata(tmp_path: Path) -> None:
    source = tmp_path / "src" / "tagkit" / "__init__.py"
    metadata = tmp_path / "src" / "tagkit.egg-info" / "PKG-INFO"
    distribution_metadata = (
        tmp_path / "src" / "tagkit-1.0.dist-info" / "METADATA"
    )
    source.parent.mkdir(parents=True)
    metadata.parent.mkdir(parents=True)
    distribution_metadata.parent.mkdir(parents=True)
    source.write_text("\"\"\"package\"\"\"\n", encoding="utf-8")
    metadata.write_text("metadata\n", encoding="utf-8")
    distribution_metadata.write_text("metadata\n", encoding="utf-8")

    files = {
        path.relative_to(tmp_path).as_posix()
        for path in iter_project_files(
            tmp_path, skip_dirs=PROJECT_SCAN_SKIP_DIRS
        )
    }

    assert "src/tagkit/__init__.py" in files
    assert "src/tagkit.egg-info/PKG-INFO" not in files
    assert "src/tagkit-1.0.dist-info/METADATA" not in files


def test_project_scan_prunes_atdo_runtime_evidence_but_keeps_source(
    tmp_path: Path,
) -> None:
    source = tmp_path / "src" / "package.py"
    runtime_evidence = (
        tmp_path / ".phase-execution" / "phases" / "11" / "coverage.txt"
    )
    source.parent.mkdir(parents=True)
    runtime_evidence.parent.mkdir(parents=True)
    source.write_text("VALUE = 1\n", encoding="utf-8")
    runtime_evidence.write_text("print('not project source')\n", encoding="utf-8")

    files = {
        path.relative_to(tmp_path).as_posix()
        for path in iter_project_files(
            tmp_path, skip_dirs=PROJECT_SCAN_SKIP_DIRS
        )
    }

    assert "src/package.py" in files
    assert ".phase-execution/phases/11/coverage.txt" not in files
