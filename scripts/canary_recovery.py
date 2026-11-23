"""Canonical Canary recovery facts shared by evidence collection and validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class CanaryRecoveryError(ValueError):
    """Canary recovery evidence is malformed or inconsistent."""


def validate_terminal_event_order(event_types: list[str]) -> None:
    """Only usage records may follow the single terminal event."""

    terminal_indexes = [
        index for index, event_type in enumerate(event_types)
        if event_type == "LoopCompleted"
    ]
    if len(terminal_indexes) > 1:
        raise CanaryRecoveryError("CANARY_TERMINAL_EVENT_INVALID")
    if not terminal_indexes:
        return
    terminal_index = terminal_indexes[0]
    if any(
        event_type != "UsageRecorded"
        for event_type in event_types[terminal_index + 1 :]
    ):
        raise CanaryRecoveryError("CANARY_EVENTS_AFTER_TERMINAL")


def journal_recovery_candidates(
    root: Path,
    actions: list[dict[str, Any]],
    accepted_results: dict[str, tuple[str, int]],
    rejection_facts: dict[str, list[dict[str, Any]]],
) -> list[tuple[str, str, str]]:
    """Return every Architect repair proven by EventStore and Outcome Journal."""

    outcome_root = root / ".ae-state" / "host-runtime" / "outcomes"
    candidates: list[tuple[str, str, str]] = []
    for action in actions:
        action_id = action.get("message_id")
        if (
            not isinstance(action_id, str)
            or not action_id
            or action_id in {".", ".."}
            or Path(action_id).name != action_id
            or "\\" in action_id
        ):
            continue
        accepted_result = accepted_results.get(action_id)
        if not isinstance(accepted_result, tuple):
            continue
        accepted_result_id, accepted_sequence = accepted_result
        if not isinstance(action.get("spawn"), dict):
            continue
        journal_path = outcome_root / f"{action_id}.json"
        try:
            journal = json.loads(journal_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CanaryRecoveryError("OUTCOME_JOURNAL_INVALID") from exc
        if not isinstance(journal, dict):
            raise CanaryRecoveryError("OUTCOME_JOURNAL_INVALID")
        history = journal.get("rejection_history")
        result = journal.get("result")
        attempt = journal.get("attempt")
        valid_history = (
            isinstance(history, list)
            and bool(history)
            and all(
                isinstance(item, dict)
                and isinstance(item.get("error_code"), str)
                and bool(item["error_code"].strip())
                and isinstance(item.get("violations"), list)
                and all(isinstance(violation, str) for violation in item["violations"])
                and isinstance(item.get("candidate_sha256"), str)
                and len(item["candidate_sha256"]) == 64
                and all(
                    character in "0123456789abcdef"
                    for character in item["candidate_sha256"]
                )
                and (
                    item.get("candidate_result_message_id") is None
                    or (
                        isinstance(item.get("candidate_result_message_id"), str)
                        and bool(item["candidate_result_message_id"])
                    )
                )
                and item.get("rejection_source") in {"core_result", "assembly"}
                for item in history
            )
        )
        action_rejections = rejection_facts.get(action_id, [])
        prior_rejections = [
            fact for fact in action_rejections
            if isinstance(fact.get("sequence"), int)
            and not isinstance(fact.get("sequence"), bool)
            and fact["sequence"] < accepted_sequence
        ]

        def rejection_matches(
            rejection: dict[str, Any],
            fact: dict[str, Any],
            action_message_id: str,
        ) -> bool:
            payload = fact.get("payload")
            return (
                fact.get("causation_id") == action_message_id
                and isinstance(payload, dict)
                and payload.get("action_message_id") == action_message_id
                and payload.get("error_code") == rejection.get("error_code")
                and payload.get("violations") == rejection.get("violations")
                and payload.get("candidate_sha256") == rejection.get("candidate_sha256")
                and payload.get("candidate_result_message_id")
                == rejection.get("candidate_result_message_id")
                and payload.get("rejection_source") == rejection.get("rejection_source")
            )

        history_is_canonical = (
            isinstance(history, list)
            and bool(history)
            and all(isinstance(item, dict) for item in history)
            and len(action_rejections) == len(prior_rejections)
            and len(history) == len(prior_rejections)
            and all(
                sum(
                    rejection_matches(rejection, fact, action_id)
                    for fact in prior_rejections
                ) == 1
                for rejection in history
            )
            and all(
                sum(
                    rejection_matches(rejection, fact, action_id)
                    for rejection in history
                ) == 1
                for fact in prior_rejections
            )
        )
        if (
            action.get("stage") == "architect"
            and journal.get("schema_version") == "1.1"
            and journal.get("status") == "accepted"
            and journal.get("action_message_id") == action_id
            and journal.get("accepted_result_message_id") == accepted_result_id
            and isinstance(result, dict)
            and result.get("message_id") == accepted_result_id
            and result.get("causation_id") == action_id
            and isinstance(attempt, int)
            and not isinstance(attempt, bool)
            and isinstance(history, list)
            and attempt == len(history) + 1
            and valid_history
            and history_is_canonical
        ):
            candidates.append((action_id, "coordinator_repair", "worker_outcomes_committed"))
    return candidates
