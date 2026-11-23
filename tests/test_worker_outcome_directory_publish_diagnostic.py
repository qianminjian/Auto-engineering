"""隔离验证普通目录改名不能充当首次提交的禁止覆盖原语。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name == "nt", reason="先记录 POSIX rename 语义；Windows 需原生验证")
def test_plain_rename_replaces_an_existing_empty_outcome_directory(
    tmp_path: Path,
) -> None:
    prepared = tmp_path / "prepared"
    prepared.mkdir()
    (prepared / "outcome.json").write_text("{}", encoding="utf-8")
    published = tmp_path / "published"
    published.mkdir()

    os.rename(prepared, published)

    assert not prepared.exists()
    assert (published / "outcome.json").read_text(encoding="utf-8") == "{}"


@pytest.mark.skipif(os.name == "nt", reason="先记录 POSIX rename 语义；Windows 需原生验证")
def test_plain_rename_rejects_an_existing_nonempty_outcome_directory(
    tmp_path: Path,
) -> None:
    prepared = tmp_path / "prepared"
    prepared.mkdir()
    (prepared / "outcome.json").write_text("new", encoding="utf-8")
    published = tmp_path / "published"
    published.mkdir()
    (published / "outcome.json").write_text("old", encoding="utf-8")

    with pytest.raises(OSError):
        os.rename(prepared, published)

    assert (published / "outcome.json").read_text(encoding="utf-8") == "old"
    assert (prepared / "outcome.json").read_text(encoding="utf-8") == "new"
