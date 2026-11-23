"""Developer 变更证据辅助逻辑。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from auto_engineering.utils.git import run_git, run_git_diff

if TYPE_CHECKING:
    from auto_engineering.engine.state import EngineState


def declared_git_paths(state: EngineState, root: Path) -> set[str]:
    """返回可安全用于 Git pathspec 的任务声明路径。

    与 ``declared_real_files`` 不同，这里保留尚未存在的路径，以便 Git
    能够识别“声明删除文件”的变更；同时拒绝项目根外路径和路径穿越。
    """
    resolved_root = root.resolve()
    paths: set[str] = set()
    for raw in getattr(state, "files_changed", []) or []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        candidate = Path(raw)
        candidate = candidate if candidate.is_absolute() else resolved_root / candidate
        try:
            relative = candidate.resolve(strict=False).relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        if relative != Path("."):
            paths.add(relative.as_posix())
    return paths


def scoped_git_diff(
    root: Path, diff_args: list[str], paths: set[str],
) -> tuple[int, str]:
    """只读取当前任务声明的 Git diff 路径。"""
    if not paths:
        return 0, ""
    return run_git_diff(root, [*diff_args, "--", *sorted(paths)])


def scoped_git_command_args(command_args: list[str], paths: set[str]) -> list[str]:
    """为 diff-tree/show 生成带任务路径边界的 Git 参数。"""
    return [*command_args, "--", *sorted(paths)] if paths else [*command_args, "--"]


def committed_git_has_scoped_changes(root: Path, paths: set[str]) -> bool:
    """检查 root commit 是否包含当前任务声明的文件变更。"""
    rc_head, _ = run_git(root, "rev-parse", "HEAD")
    if rc_head != 0:
        return False
    diff_tree_args = scoped_git_command_args(
        ["diff-tree", "--no-commit-id", "-r", "HEAD"], paths,
    )
    rc_tree, stdout_tree = run_git(root, *diff_tree_args)
    if rc_tree == 0 and stdout_tree.strip():
        return True
    show_args = scoped_git_command_args(
        ["show", "--stat", "--format=", "HEAD"], paths,
    )
    rc_show, stdout_show = run_git(root, *show_args)
    return rc_show == 0 and bool(stdout_show.strip())


def declared_real_files(state: EngineState, root: Path) -> set[str]:
    """返回位于项目内且真实存在的声明文件，拒绝路径穿越。"""
    resolved_root = root.resolve()
    evidence: set[str] = set()
    for raw in getattr(state, "files_changed", []) or []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        candidate = Path(raw)
        candidate = candidate if candidate.is_absolute() else resolved_root / candidate
        try:
            resolved = candidate.resolve(strict=True)
            relative = resolved.relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            evidence.add(relative.as_posix())
    return evidence


def verification_only_batch_ready(state: EngineState, root: Path) -> bool:
    """只为受限验证型 batch 跳过 diff 检查；后续 Core Gate 仍决定是否通过。"""
    test_results = getattr(state, "test_results", {}) or {}
    if (
        not isinstance(test_results, dict)
        or not isinstance(test_results.get("passed"), int)
        or isinstance(test_results.get("passed"), bool)
        or test_results.get("passed", 0) < 1
        or test_results.get("failed", 0) != 0
    ):
        return False
    # TickOrchestrator injects these non-persistent handles into _runtime_ctx
    # before running the Guardrail.  Direct attributes are kept as a small
    # compatibility seam for isolated callers/tests, but are not the runtime
    # contract and are absent after EngineState reconstruction.
    runtime_ctx = getattr(state, "_runtime_ctx", {}) or {}
    batch_state = getattr(state, "batch_state", None) or runtime_ctx.get(
        "batch_state"
    )
    plan = getattr(state, "_plan", None) or runtime_ctx.get("plan")
    if batch_state is None or plan is None:
        return False
    try:
        tasks = batch_state.current_batch_tasks(plan)
    except (AttributeError, TypeError, ValueError):
        return False
    if not tasks:
        return False
    targets = [
        str(target)
        for task in tasks
        for target in getattr(task, "target_files", ()) or ()
    ]
    # A targetless batch may verify prior work, but it may not silently turn
    # an implementation task into a no-diff success.
    if not targets and not all(
        getattr(task, "kind", "") in {"test", "contract_test"}
        for task in tasks
    ):
        return False
    resolved_root = root.resolve()
    for target in targets:
        candidate = Path(target)
        candidate = candidate if candidate.is_absolute() else resolved_root / candidate
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(resolved_root)
        except (OSError, ValueError):
            return False
        if not resolved.is_file():
            return False
    return True
