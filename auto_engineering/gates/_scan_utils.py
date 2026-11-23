"""Shared file-scanning infrastructure for Gate implementations.

Extracted from safety.py and audit.py (P1-13 dedup).
"""

from __future__ import annotations

import ast
import io
import logging
import re
import tokenize
from pathlib import Path

from auto_engineering.utils.project_files import (
    PROJECT_SCAN_SKIP_DIRS,
    iter_project_files,
)

__all__ = [
    "DEFAULT_MAX_FILE_MB",
    "DEFAULT_SKIP_DIRS",
    "find_python_comment_markers",
    "find_silent_except_lines",
    "iter_scan_files",
    "read_file_safe",
    "read_file_with_status",
    "should_skip_path",
]

_logger = logging.getLogger("ae.gates.scan_utils")

DEFAULT_MAX_FILE_MB = 5

# Audit/Safety 共享同一套业务源码扫描边界；依赖运行时、生成物和测试夹具
# 不属于被 Gate 评估的业务实现，避免两个 Gate 各自维护一份易漂移的列表。
DEFAULT_SKIP_DIRS = PROJECT_SCAN_SKIP_DIRS | {"tests"}


def find_python_comment_markers(
    content: str, pattern: re.Pattern[str]
) -> list[tuple[int, str]]:
    """Find regex markers in Python comments, excluding strings and docstrings."""
    markers: list[tuple[int, str]] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(content).readline):
            if token.type != tokenize.COMMENT:
                continue
            markers.extend(
                (token.start[0], match.group())
                for match in pattern.finditer(token.string)
            )
    except (IndentationError, tokenize.TokenError):
        return markers
    return markers


def find_silent_except_lines(content: str) -> list[int]:
    """返回仅空处理或仅 ``pass`` 的异常处理行号。"""
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []
    lines = content.splitlines()
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler)
        and "noqa" not in lines[node.lineno - 1].lower()
        and (not node.body or all(isinstance(statement, ast.Pass) for statement in node.body))
    ]


def read_file_safe(path: Path, max_size_mb: int = DEFAULT_MAX_FILE_MB) -> str | None:
    """Read file content with size guard and error handling.

    Returns None if the file is too large or unreadable.
    """
    content, _reason = read_file_with_status(path, max_size_mb)
    return content


def read_file_with_status(
    path: Path,
    max_size_mb: int = DEFAULT_MAX_FILE_MB,
) -> tuple[str | None, str | None]:
    """读取文本并区分超限、文件状态失败和读取失败。"""

    try:
        size_mb = path.stat().st_size / (1024 * 1024)
    except OSError:
        _logger.debug("scan: 无法读取文件状态 %s", path)
        return None, "stat_failed"
    if size_mb > max_size_mb:
        return None, "size_limit_exceeded"
    try:
        return path.read_text(errors="ignore"), None
    except OSError:
        _logger.debug("scan: 不可读文件 %s", path)
        return None, "read_failed"


def should_skip_path(path: Path, skip_dirs: set[str]) -> bool:
    """Check if path is inside any skip_dir."""
    return any(part in skip_dirs for part in path.parts)


def iter_scan_files(
    project_root: Path,
    *,
    extensions: set[str] | None = None,
    skip_dirs: set[str] | None = None,
) -> list[tuple[Path, str]]:
    """Collect files matching extensions, excluding skip_dirs.

    Returns list of (absolute_path, relative_path_str).
    """
    root = project_root.resolve()
    _skip = skip_dirs if skip_dirs is not None else set()
    _exts = extensions
    files: list[tuple[Path, str]] = []
    for path in iter_project_files(root, skip_dirs=_skip):
        if should_skip_path(path, _skip):
            continue
        if _exts is not None and path.suffix.lower() not in _exts:
            continue
        rel = str(path.relative_to(root))
        files.append((path, rel))
    return files
