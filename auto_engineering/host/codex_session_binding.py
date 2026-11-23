"""把真实 Codex SessionStart 身份绑定到单次宿主适配器运行。"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

_RUN_ID = re.compile(r"[0-9a-f]{32}\Z")


class CodexSessionBindingError(ValueError):
    """宿主会话绑定缺失、损坏或与本次运行冲突。"""


class CodexAdapterSessionBindingStore:
    """保存并读取当前项目、当前适配器运行唯一对应的 Codex Session ID。"""

    def __init__(self, project_root: Path, adapter_run_id: str) -> None:
        self.project_root = project_root.resolve()
        if not _RUN_ID.fullmatch(adapter_run_id):
            raise CodexSessionBindingError("SESSION_BINDING_INVALID: 运行编号格式无效")
        self.adapter_run_id = adapter_run_id
        self.path = (
            self.project_root / ".ae-state" / "host-runtime"
            / "codex-session-bindings" / f"{adapter_run_id}.json"
        )

    def bind(self, session_id: str) -> None:
        if not isinstance(session_id, str) or not session_id or len(session_id) > 256:
            raise CodexSessionBindingError("SESSION_BINDING_INVALID: 会话编号无效")
        if "\x00" in session_id:
            raise CodexSessionBindingError("SESSION_BINDING_INVALID: 会话编号无效")

        parent = self.path.parent
        self._validate_path(parent)
        parent.mkdir(parents=True, exist_ok=True)
        self._validate_path(parent)
        payload = {
            "schema_version": "1.0",
            "project_root": str(self.project_root),
            "adapter_run_id": self.adapter_run_id,
            "session_id": session_id,
        }
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".codex-session-", dir=parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, self.path)
            except FileExistsError:
                if self.load() != session_id:
                    raise CodexSessionBindingError(
                        "SESSION_BINDING_CONFLICT: 本次运行已绑定其他会话"
                    ) from None
        except OSError as exc:
            raise CodexSessionBindingError(
                "SESSION_BINDING_WRITE_FAILED: 无法保存 Codex 会话绑定"
            ) from exc
        finally:
            temporary.unlink(missing_ok=True)

    def load(self) -> str:
        self._validate_path(self.path.parent)
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise CodexSessionBindingError(
                "SESSION_BINDING_MISSING: 尚未收到 Codex SessionStart 身份"
            ) from exc
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CodexSessionBindingError(
                "SESSION_BINDING_INVALID: 绑定文件不可读"
            ) from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != "1.0"
            or payload.get("project_root") != str(self.project_root)
            or payload.get("adapter_run_id") != self.adapter_run_id
            or not isinstance(payload.get("session_id"), str)
            or not payload["session_id"]
            or len(payload["session_id"]) > 256
            or "\x00" in payload["session_id"]
        ):
            raise CodexSessionBindingError(
                "SESSION_BINDING_INVALID: 绑定身份与当前项目或运行不匹配"
            )
        return payload["session_id"]

    def _validate_path(self, parent: Path) -> None:
        resolved = parent.resolve()
        if (
            self.project_root not in resolved.parents
            or resolved.is_symlink()
            or self.path.is_symlink()
        ):
            raise CodexSessionBindingError(
                "SESSION_BINDING_INVALID: 绑定路径逃逸项目根目录"
            )
