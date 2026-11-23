"""Action Outcome Journal 文件路径的唯一安全构造器。"""

from __future__ import annotations

import re
from pathlib import Path

_SAFE_ACTION_MESSAGE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


class OutcomeJournalPathError(ValueError):
    """Action 身份不能安全映射到项目内的 Journal 文件。"""


def is_safe_action_message_id(value: object) -> bool:
    """Action ID 必须是可移植的单一路径文件名。"""

    return isinstance(value, str) and _SAFE_ACTION_MESSAGE_ID.fullmatch(value) is not None


def outcome_journal_path(project_root: Path, action_message_id: object) -> Path:
    """构造并校验 Journal 路径，拒绝路径穿越及逃出项目的符号链接。"""

    root = project_root.resolve()
    if not is_safe_action_message_id(action_message_id):
        raise OutcomeJournalPathError("ACTION_IDENTITY_INVALID")
    candidate = (
        root
        / ".ae-state/host-runtime/outcomes"
        / f"{action_message_id}.json"
    )
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        raise OutcomeJournalPathError("ACTION_IDENTITY_INVALID") from exc
    if root not in resolved.parents:
        raise OutcomeJournalPathError("ACTION_IDENTITY_INVALID")
    return resolved
