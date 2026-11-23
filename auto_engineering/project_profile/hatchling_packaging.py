"""Hatchling wheel/sdist 配置的安全校验。"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath

from auto_engineering.utils.project_files import PROJECT_SCAN_SKIP_DIRS

REQUIRED_SDIST_EXCLUDES = frozenset(
    {
        "/.ae-state",
        "/.ae-runtime",
        "/.venv",
        "/dist",
        "/build",
        "/_scratch",
        "/**/__pycache__",
    }
)


def _hatch_target(
    pyproject: Mapping[str, object], target: str
) -> Mapping[str, object] | None:
    build = _hatch_build(pyproject)
    targets = build.get("targets") if build is not None else None
    selected = targets.get(target) if isinstance(targets, Mapping) else None
    return selected if isinstance(selected, Mapping) else None


def _hatch_build(pyproject: Mapping[str, object]) -> Mapping[str, object] | None:
    """返回 Hatch 共享 build 配置，供各 target 继承默认选项。"""

    tool = pyproject.get("tool")
    hatch = tool.get("hatch") if isinstance(tool, Mapping) else None
    build = hatch.get("build") if isinstance(hatch, Mapping) else None
    return build if isinstance(build, Mapping) else None


def _hatch_sdist_option(pyproject: Mapping[str, object], key: str) -> object:
    """按 Hatch 规则读取 sdist 覆盖项，否则回退共享 build 默认值。"""

    sdist = _hatch_target(pyproject, "sdist")
    if sdist is not None and key in sdist:
        return sdist[key]
    build = _hatch_build(pyproject)
    return build.get(key) if build is not None else None


def hatch_wheel_packages(pyproject: Mapping[str, object]) -> object:
    wheel = _hatch_target(pyproject, "wheel")
    return wheel.get("packages") if wheel is not None else None


def hatch_sdist_excludes(pyproject: Mapping[str, object]) -> object:
    return _hatch_sdist_option(pyproject, "exclude")


def _hatch_sdist_includes(pyproject: Mapping[str, object]) -> object:
    return _hatch_sdist_option(pyproject, "include")


def _has_unsafe_sdist_tree(path: Path) -> bool:
    """白名单目录中不允许运行态目录或 symlink 被递归打入源码包。"""
    if path.is_symlink():
        return True
    if not path.is_dir():
        return False
    try:
        for directory, directories, files in os.walk(
            path, topdown=True, followlinks=False
        ):
            current = Path(directory)
            if any((current / name).is_symlink() for name in directories):
                return True
            if any(
                name in PROJECT_SCAN_SKIP_DIRS and name != "__pycache__"
                for name in directories
            ):
                return True
            # PEP 517 backends may leave generated metadata beneath a source root.
            # It is not application source and must not turn a valid explicit
            # source-root allowlist into a false packaging gap.
            directories[:] = [
                name for name in directories
                if not name.endswith((".egg-info", ".dist-info"))
            ]
            if any((current / name).is_symlink() for name in (*directories, *files)):
                return True
    except OSError:
        return True
    return False


def _safe_include_root(value: str) -> str | None:
    normalized = value.strip().replace("\\", "/").rstrip("/")
    path = PurePosixPath(normalized)
    if (
        not normalized
        or normalized == "."
        or path.is_absolute()
        or ":" in path.parts[0]
        or any(part in {"", ".", ".."} for part in path.parts)
        or any(char in normalized for char in "*?[]")
    ):
        return None
    return path.as_posix()


def hatch_sdist_has_safe_include_allowlist(
    project_root: Path,
    pyproject: Mapping[str, object],
    source_roots: Sequence[str],
    safe_resolve: Callable[[Path], Path | None],
) -> bool:
    """只接受精确列出源码根、声明测试根与 pyproject.toml 的白名单。"""
    raw_includes = _hatch_sdist_includes(pyproject)
    if (
        isinstance(raw_includes, (str, bytes))
        or not isinstance(raw_includes, Sequence)
        or not raw_includes
        or any(not isinstance(item, str) or not item.strip() for item in raw_includes)
    ):
        return False

    declared_sources = {
        normalized
        for root in source_roots
        if (normalized := _safe_include_root(root)) is not None
    }
    if not declared_sources or len(declared_sources) != len(source_roots):
        return False

    tool = pyproject.get("tool")
    pytest_tool = tool.get("pytest") if isinstance(tool, Mapping) else None
    pytest_options = (
        pytest_tool.get("ini_options") if isinstance(pytest_tool, Mapping) else None
    )
    raw_test_roots = (
        pytest_options.get("testpaths")
        if isinstance(pytest_options, Mapping)
        else None
    )
    if isinstance(raw_test_roots, str):
        test_values: Sequence[object] = (raw_test_roots,)
    elif isinstance(raw_test_roots, Sequence) and not isinstance(
        raw_test_roots, (str, bytes)
    ):
        test_values = raw_test_roots
    else:
        test_values = ()
    declared_tests = {
        normalized
        for root in test_values
        if isinstance(root, str)
        and (normalized := _safe_include_root(root)) is not None
    }
    allowed_roots = declared_sources | declared_tests

    includes = {_safe_include_root(item) for item in raw_includes}
    if None in includes or "pyproject.toml" not in includes:
        return False
    normalized_includes = {item for item in includes if item is not None}
    if not declared_sources.issubset(normalized_includes):
        return False
    if any(
        item != "pyproject.toml" and item not in allowed_roots
        for item in normalized_includes
    ):
        return False

    root = safe_resolve(project_root)
    if root is None:
        return False
    return not any(
        _has_unsafe_sdist_tree(root / item)
        for item in normalized_includes
        if item != "pyproject.toml"
    )
