"""从唯一的 Codex 子会话元数据核对线程编号与宿主路径。"""
import json
import os
from pathlib import Path
from uuid import UUID


def resolve_handles(
    root: Path, spawns: list[tuple[object, object, str]], wanted: set[str],
) -> tuple[str, ...]:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    result: list[str] = []
    for parent, sender, child in spawns:
        result.append(child)
        if child in wanted or not parent or parent != sender or home.is_relative_to(root.resolve()):
            continue
        try:
            if str(UUID(child)) != child:
                continue
            paths = list((home / "sessions").glob(f"????/??/??/rollout-*-{child}.jsonl"))
            if len(paths) != 1 or paths[0].resolve() != paths[0] or not paths[0].is_file():
                continue
            with paths[0].open(encoding="utf-8") as stream:
                event = json.loads(stream.readline(2_000_000))
        except (OSError, ValueError, RuntimeError):
            # 保留原编号，交回原有严格集合校验。
            continue
        if not isinstance(event, dict) or event.get("type") != "session_meta":
            continue
        meta = event.get("payload")
        if (
            isinstance(meta, dict) and meta.get("id") == child
            and meta.get("thread_source") == "subagent"
            and meta.get("parent_thread_id") == parent
            and meta.get("cwd") == str(root.resolve())
            and isinstance(meta.get("agent_path"), str) and meta["agent_path"] in wanted
        ):
            result[-1] = meta["agent_path"]
    return tuple(result)
