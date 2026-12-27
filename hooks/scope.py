"""仅使用隔离的标准库，避免加载项目中的同名模块或旧运行环境。"""
from __future__ import annotations

import json
import os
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
