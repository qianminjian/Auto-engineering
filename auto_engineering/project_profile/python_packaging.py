"""Python PEP 517 包装前置校验。

该模块只做确定性静态检查。实际 ``uv build`` 仍由 ProjectProfile 的
Setup Gate 执行，避免把运行时副作用塞进 Provider。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

from auto_engineering.project_profile.hatchling_packaging import (
    REQUIRED_SDIST_EXCLUDES,
    hatch_sdist_excludes,
    hatch_sdist_has_safe_include_allowlist,
    hatch_wheel_packages,
)
from auto_engineering.utils.project_files import (
    PROJECT_SCAN_SKIP_DIRS,
    iter_project_files,
)

PYTHON_PACKAGING_GAP = "python_packaging"
HATCHLING_SDIST_EXCLUDE_EXAMPLE = (
    'exclude = ["/.ae-state", "/.ae-runtime", "/.venv", "/dist", '
    '"/build", "/_scratch", "/**/__pycache__"]'
)
def _safe_resolve(path: Path) -> Path | None:
    """解析路径前逐个核验已存在的前缀，拒绝循环或断裂 symlink。"""
    for candidate in (path, *path.parents):
        try:
            if not candidate.exists() and not candidate.is_symlink():
                continue
            candidate.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            return None
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _is_python_package(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        return any(
            candidate.name == "__init__.py"
            for candidate in iter_project_files(
                path,
                skip_dirs=PROJECT_SCAN_SKIP_DIRS,
            )
        )
    except OSError:
        return False


def _has_packaged_source(project_root: Path, source_roots: Sequence[str]) -> bool:
    resolved_root = _safe_resolve(project_root)
    if resolved_root is None:
        return False
    project_root = resolved_root
    for root in source_roots:
        candidate = project_root / root
        resolved = _safe_resolve(candidate)
        if resolved is None or not resolved.is_relative_to(project_root):
            continue
        if _is_python_package(resolved):
            return True
    return False


def has_packaged_python_source(project_root: Path, source_roots: Sequence[str]) -> bool:
    """判断源码根下是否存在可发布的 regular package。"""

    return _has_packaged_source(project_root, source_roots)


def _safe_existing_package(project_root: Path, value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    normalized = value.strip().replace("\\", "/")
    relative = PurePosixPath(normalized)
    if (
        relative.is_absolute()
        or normalized in {"", "."}
        or any(part in {"", ".."} for part in relative.parts)
    ):
        return False
    candidate = project_root / relative.as_posix()
    resolved_root = _safe_resolve(project_root)
    resolved = _safe_resolve(candidate)
    if (
        resolved_root is None
        or resolved is None
        or not resolved.is_relative_to(resolved_root)
    ):
        return False
    return resolved.is_dir() and _is_python_package(resolved)


def _planned_package_dirs(
    project_root: Path,
    source_roots: Sequence[str],
    file_targets: Sequence[str],
) -> frozenset[Path] | None:
    """只接受源码根内、未逃逸项目根的计划 package 标记。"""
    root = _safe_resolve(project_root)
    if root is None:
        return None
    allowed_roots_list: list[Path] = []
    for source_root in source_roots:
        resolved = _safe_resolve(root / source_root)
        if resolved is None:
            return None
        allowed_roots_list.append(resolved)
    allowed_roots = tuple(allowed_roots_list)
    planned: set[Path] = set()
    for target in file_targets:
        relative = PurePosixPath(target.replace("\\", "/"))
        if (
            relative.name != "__init__.py"
            or relative.is_absolute()
            or ".." in relative.parts
        ):
            continue
        candidate = _safe_resolve(root / relative.as_posix())
        if candidate is None:
            return None
        if candidate.is_relative_to(root) and any(
            candidate.is_relative_to(source_root)
            for source_root in allowed_roots
            if source_root.is_relative_to(root)
        ):
            planned.add(candidate.parent)
    return frozenset(planned)


def _safe_planned_package(
    project_root: Path,
    value: object,
    planned_dirs: frozenset[Path],
) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    relative = PurePosixPath(value.strip().replace("\\", "/"))
    if relative.is_absolute() or ".." in relative.parts:
        return False
    root = _safe_resolve(project_root)
    resolved = _safe_resolve(project_root / relative.as_posix())
    return root is not None and resolved in planned_dirs


def _normalizes_to_hatchling_distribution(requirement: str) -> bool:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    if match is None:
        return False
    normalized = re.sub(r"[-_.]+", "-", match.group(1)).lower()
    return normalized == "hatchling"


def python_packaging_gap_diagnostics(
    project_root: Path,
    pyproject: Mapping[str, object],
    source_roots: Sequence[str],
    *,
    planned_file_targets: Sequence[str] = (),
) -> tuple[str, ...]:
    """说明 Python 包装检查失败的具体配置项，不返回项目文件内容。"""

    planned_dirs = _planned_package_dirs(
        project_root, source_roots, planned_file_targets
    )
    if planned_dirs is None:
        return ("源码包路径无法在项目目录内安全确认。",)
    if not planned_dirs and not _has_packaged_source(project_root, source_roots):
        return ()
    build_system = pyproject.get("build-system")
    if not isinstance(build_system, Mapping):
        return ("缺少有效的 [build-system] 构建配置。",)
    backend = build_system.get("build-backend")
    if not isinstance(backend, str) or not backend.strip():
        return ("[build-system].build-backend 必须是非空字符串。",)
    requires = build_system.get("requires")
    if (
        isinstance(requires, (str, bytes))
        or not isinstance(requires, Sequence)
        or not requires
        or any(not isinstance(item, str) or not item.strip() for item in requires)
    ):
        return ("[build-system].requires 必须是非空依赖列表。",)
    if backend.strip() != "hatchling.build":
        return ()

    diagnostics: list[str] = []
    if not any(_normalizes_to_hatchling_distribution(item) for item in requires):
        diagnostics.append(
            "[build-system].requires 必须包含 Hatchling 安装包；"
            "`hatchling.build` 是构建后端模块路径，不是安装包名。"
        )
    excludes = hatch_sdist_excludes(pyproject)
    has_required_excludes = (
        not isinstance(excludes, (str, bytes))
        and isinstance(excludes, Sequence)
        and REQUIRED_SDIST_EXCLUDES.issubset(
            item for item in excludes if isinstance(item, str)
        )
    )
    if not has_required_excludes and not hatch_sdist_has_safe_include_allowlist(
        project_root, pyproject, source_roots, _safe_resolve
    ):
        diagnostics.append(
            "Hatchling sdist 必须使用完整运行态排除项，或仅列源码根、测试根和 "
            "pyproject.toml 的安全 include 白名单。"
        )
        tool = pyproject.get("tool")
        hatch = tool.get("hatch") if isinstance(tool, Mapping) else None
        build = hatch.get("build") if isinstance(hatch, Mapping) else None
        targets = build.get("targets") if isinstance(build, Mapping) else None
        sdist = targets.get("sdist") if isinstance(targets, Mapping) else None
        includes = sdist.get("include") if isinstance(sdist, Mapping) else None
        pytest_tool = tool.get("pytest") if isinstance(tool, Mapping) else None
        pytest_options = (
            pytest_tool.get("ini_options")
            if isinstance(pytest_tool, Mapping) else None
        )
        testpaths = (
            pytest_options.get("testpaths")
            if isinstance(pytest_options, Mapping) else None
        )
        if (
            isinstance(includes, list)
            and any(item in {"tests", "tests/"} for item in includes if isinstance(item, str))
            and not (
                testpaths == "tests"
                or (isinstance(testpaths, list) and "tests" in testpaths)
            )
        ):
            diagnostics.append(
                "sdist include 列出 tests/，但测试根未声明；请在 "
                "[tool.pytest.ini_options] 添加 testpaths = ['tests']。"
            )
    if "src" in source_roots:
        packages = hatch_wheel_packages(pyproject)
        if (
            isinstance(packages, (str, bytes))
            or not isinstance(packages, Sequence)
            or not packages
            or not all(
                _safe_existing_package(project_root, value)
                or _safe_planned_package(project_root, value, planned_dirs)
                for value in packages
            )
        ):
            diagnostics.append(
                "Hatchling src 布局必须在 "
                "[tool.hatch.build.targets.wheel].packages 指向真实包目录。"
            )
    return tuple(diagnostics)


def python_packaging_gaps(
    project_root: Path,
    pyproject: Mapping[str, object],
    source_roots: Sequence[str],
    *,
    planned_file_targets: Sequence[str] = (),
) -> tuple[str, ...]:
    """返回需要在 Setup 阶段修复的 Python 包装能力缺口。

    只有确定存在 ``__init__.py`` 包源码时才要求可发布包装；纯脚本项目
    仍使用 compileall。Hatchling 的 src layout 必须显式绑定 wheel package，
    防止 ``uv sync`` 通过但 ``uv build`` 在业务阶段才崩溃。
    """
    return (
        (PYTHON_PACKAGING_GAP,)
        if python_packaging_gap_diagnostics(
            project_root,
            pyproject,
            source_roots,
            planned_file_targets=planned_file_targets,
        )
        else ()
    )


def python_build_command(
    source_roots: Sequence[str],
    packaging_gaps: Sequence[str],
    *,
    packaged_source: bool = False,
) -> tuple[str, ...]:
    """为 Python Profile 选择真实构建门禁；不满足包装前置时保守编译。"""

    if packaged_source and PYTHON_PACKAGING_GAP not in packaging_gaps:
        return ("uv", "build")
    return ("uv", "run", "python", "-m", "compileall", "-q", *source_roots)


__all__ = [
    "HATCHLING_SDIST_EXCLUDE_EXAMPLE",
    "PYTHON_PACKAGING_GAP",
    "has_packaged_python_source",
    "python_build_command",
    "python_packaging_gap_diagnostics",
    "python_packaging_gaps",
]
