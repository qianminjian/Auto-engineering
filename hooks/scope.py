"""仅使用隔离的标准库，避免加载项目中的同名模块或旧运行环境。"""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path


def read_record(path: Path, limit: int = 65536) -> dict:
    if not path.is_file() or path.resolve(strict=True) != path or path.stat().st_size > limit:
        return {}
    record = json.loads(path.read_bytes())
    return record if isinstance(record, dict) else {}


def late_worker(runtime: Path, session: str) -> bool:
    # SessionEnd 先到时，允许原会话补交子任务终态。最终身份仍由原处理器复核。
    reports = read_record(runtime / "stop-report-index.json", 4194304).get("reports")
    if not isinstance(reports, dict):
        return False
    for name, entry in reports.items():
        if not isinstance(entry, dict) or entry.get("host_session_id") != session:
            continue
        if len(name) != 69 or not name.endswith(".json") or not all(
            c in "0123456789abcdef" for c in name[:-5]
        ):
            continue
        report = read_record(runtime / "stop-reports" / name)
        if (
            report.get("host_session_id") == session
            and report.get("platform") == "claude-code"
            and report.get("disposition") == "CONTINUE"
            and report.get("lease_cleared") is True
        ):
            return True
    return False


def diagnose(root: Path, payload: dict) -> None:
    """仅追加到操作者预建的私有文件，分类值全部来自固定集合。"""
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        return
    path = root / ".ae-codex-diagnostic.jsonl"
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return
        import fcntl

        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size >= 65536):
                return
            event = payload.get("hook_event_name")
            tool = payload.get("tool_name")
            names = ("spawn_agent", "wait_agent", "wait", "Agent", "Bash", "exec_command",
                     "collaboration.spawn_agent", "collaboration.wait_agent",
                     "collaborationspawn_agent", "collaborationwait_agent",
                     "collaboration__spawn_agent", "collaboration__wait_agent",
                     "multi_agent_v1__spawn_agent", "multi_agent_v1__wait_agent",
                     "multi_agent_v1wait_agent", "multi_agent_v1.wait_agent")
            fields = {"task_name", "message", "prompt", "agent_id", "timeout_ms", "targets",
                      "timed_out", "status", "result", "last_assistant_message", "tool_response",
                      "tool_input", "tool_output", "tool_result", "agent_type", "instructions",
                      "agent_path", "nickname", "id", "name", "agent_name", "agent_ids", "items"}
            lease = read_record(root / ".ae-state/host-runtime/active-lease.json")
            binding = "no_lease" if not lease else (
                "owner" if lease.get("host_session_id") == payload.get("session_id") else "different_session"
            )
            record = {"event": event if event in ("PreToolUse", "PostToolUse", "Stop",
                                                  "SubagentStop", "SessionStart", "SessionEnd") else "other",
                      "tool": tool if tool in names else "other", "fields": sorted(fields & payload.keys()),
                      "binding": binding, "root_handle": str(payload.get("agent_id", "")).startswith("/root/")}
            for key, source in (("input", "tool_input"), ("output", "tool_response")):
                obj = payload.get(source)
                if isinstance(obj, str):
                    try:
                        obj = json.loads(obj)
                    except (ValueError, RecursionError):
                        obj = None
                record[key] = sorted(fields & obj.keys()) if isinstance(obj, dict) else []
                if isinstance(obj, dict):
                    record[key + "_extra"] = bool(obj.keys() - fields)
                    if key == "output" and isinstance(obj.get("task_name"), str):
                        record["root_handle"] = obj["task_name"].startswith("/root/")
            line = (json.dumps(record) + "\n").encode()
            if info.st_size + len(line) <= 65536:
                os.write(fd, line)
        finally:
            os.close(fd)
    except (OSError, ValueError, RuntimeError):
        # 诊断不可用时不影响真实回调，也不把本机路径写入宿主。
        return


def active_root(host: str) -> Path | None:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict):
        return None
    cwd = payload.get("cwd")
    session = payload.get("session_id")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return None
    if not isinstance(session, str) or not session.strip():
        return None
    root = Path(cwd).resolve(strict=True)
    if not root.is_dir() or "\n" in str(root):
        return None
    if host == "codex":
        diagnose(root, payload)
    if (
        host == "codex"
        and os.environ.get("AE_CODEX_HOOK_EVENT") == "SessionStart"
        and os.environ.get("AE_HOST_ADAPTER_ACTIVE") == "1"
        and os.environ.get("AE_HOST_ADAPTER_SESSION_RUN_ID")
        and Path(os.environ.get("AE_INVOCATION_PROJECT_ROOT") or ".").resolve() == root
    ):
        return root
    path = root / ".ae-state/host-runtime/active-lease.json"
    if (
        host == "claude-code"
        and payload.get("hook_event_name") == "SubagentStop"
        and not path.exists()
        and not path.is_symlink()
        and late_worker(path.parent, session)
    ):
        return root
    lease = read_record(path)
    if (
        lease.get("schema_version") == "1.0"
        and all(isinstance(lease.get(k), str) and lease[k]
                for k in ("thread_id", "action_message_id", "build_id"))
        and lease.get("platform") == host
        and lease.get("host_session_id") == session
        and lease.get("disposition") == "CONTINUE"
    ):
        return root
    return None


if __name__ == "__main__":
    try:
        project = active_root(sys.argv[1])
    except (OSError, ValueError, RuntimeError):
        sys.exit(0)
    if project:
        print(project)
