"""从 Action-scoped OutcomeJournal 读取显式人工恢复次数。"""

from __future__ import annotations

from collections.abc import Sequence

from auto_engineering.host.outcome_journal import (
    OutcomeJournal,
    OutcomeJournalTransitionError,
)


def manual_reopen_count(
    journal: OutcomeJournal,
    action_message_ids: Sequence[str],
) -> int:
    """统计指定 Action journal 中正式记录的人工 assembly reopen。"""

    count = 0
    for action_message_id in dict.fromkeys(action_message_ids):
        record = journal.load(action_message_id)
        if record is None:
            continue
        history = record.get("rejection_history")
        if not isinstance(history, list):
            raise OutcomeJournalTransitionError("OUTCOME_JOURNAL_INVALID")
        for item in history:
            if not isinstance(item, dict):
                raise OutcomeJournalTransitionError("OUTCOME_JOURNAL_INVALID")
            if "reopened_reason" not in item:
                continue
            reason = item.get("reopened_reason")
            if not isinstance(reason, str) or not reason.strip():
                raise OutcomeJournalTransitionError("OUTCOME_JOURNAL_INVALID")
            count += 1
    return count
