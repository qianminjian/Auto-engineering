"""原生 Worker 回包落盘路径身份回归。"""

from __future__ import annotations

import os

import pytest

from auto_engineering.host.native_result_capture import (
    NativeResultCaptureError,
    capture_bound_native_result,
    capture_unbound_native_result,
    validate_native_result_evidence,
    verify_bound_native_result,
)
from auto_engineering.host.path_contract import worker_native_result_path


def _capture_bound(root, payload: bytes) -> tuple[str, str]:
    action_id = "action-1"
    worker_id = "developer-0"
    generation = 2
    native_ref = worker_native_result_path(action_id, worker_id, generation)
    capture_bound_native_result(
        root,
        action_message_id=action_id,
        worker_id=worker_id,
        execution_generation=generation,
        fencing_token="f" * 64,
        native_result_ref=native_ref,
        raw_envelope=payload,
    )
    return native_ref, f"{native_ref}.capture.json"


def test_bound_capture_rejects_noncanonical_path_before_writing(tmp_path) -> None:
    native_ref = ".ae-state/host-runtime/native-results/arbitrary.json"

    with pytest.raises(
        NativeResultCaptureError,
        match="WORKER_NATIVE_RESULT_PATH_INVALID",
    ):
        capture_bound_native_result(
            tmp_path,
            action_message_id="action-1",
            worker_id="developer-0",
            execution_generation=2,
            fencing_token="f" * 64,
            native_result_ref=native_ref,
            raw_envelope=b'{"result":{"ok":true}}',
        )

    assert not (tmp_path / native_ref).exists()


def test_bound_capture_is_idempotent_for_identical_bytes_and_verifiable(tmp_path) -> None:
    payload = b'{"result":{"ok":true}}'
    native_ref, receipt_ref = _capture_bound(tmp_path, payload)
    receipt_before = (tmp_path / receipt_ref).read_bytes()

    _capture_bound(tmp_path, payload)

    assert (tmp_path / native_ref).read_bytes() == payload
    assert (tmp_path / receipt_ref).read_bytes() == receipt_before
    verify_bound_native_result(
        tmp_path,
        action_message_id="action-1",
        worker_id="developer-0",
        execution_generation=2,
        fencing_token="f" * 64,
        native_result_ref=native_ref,
        raw_envelope=payload,
    )


def test_bound_capture_rejects_changed_bytes_without_overwriting_evidence(tmp_path) -> None:
    original = b'{"result":{"ok":true}}'
    changed = b'{"result":{"ok":false}}'
    native_ref, receipt_ref = _capture_bound(tmp_path, original)
    receipt_before = (tmp_path / receipt_ref).read_bytes()

    with pytest.raises(
        NativeResultCaptureError,
        match="WORKER_NATIVE_RESULT_CONFLICT",
    ):
        _capture_bound(tmp_path, changed)

    assert (tmp_path / native_ref).read_bytes() == original
    assert (tmp_path / receipt_ref).read_bytes() == receipt_before


def test_plain_completion_evidence_requires_matching_capture_receipt(tmp_path) -> None:
    native_ref, receipt_ref = _capture_bound(tmp_path, b"completed")
    kwargs = {
        "action_message_id": "action-1",
        "worker_id": "developer-0",
        "execution_generation": 2,
        "fencing_token": "f" * 64,
        "native_result_ref": native_ref,
        "raw_envelope": b"completed",
    }

    validate_native_result_evidence(tmp_path, **kwargs)
    (tmp_path / receipt_ref).unlink()

    with pytest.raises(
        NativeResultCaptureError,
        match="WORKER_NATIVE_RESULT_CONTENT_MISMATCH",
    ):
        validate_native_result_evidence(tmp_path, **kwargs)


def test_bound_json_evidence_rejects_changed_bytes_after_capture(tmp_path) -> None:
    native_ref, _ = _capture_bound(tmp_path, b'{"result":{"ok":true}}')
    changed = b'{"result":{"ok":false}}'
    (tmp_path / native_ref).write_bytes(changed)

    with pytest.raises(
        NativeResultCaptureError,
        match="WORKER_NATIVE_RESULT_CONTENT_MISMATCH",
    ):
        validate_native_result_evidence(
            tmp_path,
            action_message_id="action-1",
            worker_id="developer-0",
            execution_generation=2,
            fencing_token="f" * 64,
            native_result_ref=native_ref,
            raw_envelope=changed,
        )


def test_bound_json_evidence_rejects_receipt_symlink(tmp_path) -> None:
    payload = b'{"result":{"ok":true}}'
    native_ref, receipt_ref = _capture_bound(tmp_path, payload)
    receipt = tmp_path / receipt_ref
    outside = tmp_path.parent / f"{tmp_path.name}-external-receipt.json"
    outside.write_bytes(receipt.read_bytes())
    receipt.unlink()
    os.symlink(outside, receipt)

    with pytest.raises(
        NativeResultCaptureError,
        match="WORKER_NATIVE_RESULT_CONTENT_MISMATCH",
    ):
        validate_native_result_evidence(
            tmp_path,
            action_message_id="action-1",
            worker_id="developer-0",
            execution_generation=2,
            fencing_token="f" * 64,
            native_result_ref=native_ref,
            raw_envelope=payload,
        )


def test_legacy_json_evidence_without_capture_receipt_remains_accepted(tmp_path) -> None:
    native_ref = worker_native_result_path("action-1", "developer-0", 2)
    payload = b'{"result":{"ok":true}}'
    capture_unbound_native_result(
        tmp_path, native_result_ref=native_ref, raw_envelope=payload,
    )

    validate_native_result_evidence(
        tmp_path,
        action_message_id="action-1",
        worker_id="developer-0",
        execution_generation=2,
        fencing_token=None,
        native_result_ref=native_ref,
        raw_envelope=payload,
    )

    with pytest.raises(
        NativeResultCaptureError,
        match="WORKER_NATIVE_RESULT_CONTENT_MISMATCH",
    ):
        validate_native_result_evidence(
            tmp_path,
            action_message_id="action-1",
            worker_id="developer-0",
            execution_generation=2,
            fencing_token="f" * 64,
            native_result_ref=native_ref,
            raw_envelope=payload,
            require_receipt=True,
        )


def test_unrecognized_plain_native_result_is_rejected(tmp_path) -> None:
    native_ref, _ = _capture_bound(tmp_path, b"complete")

    with pytest.raises(
        NativeResultCaptureError,
        match="WORKER_NATIVE_RESULT_CONTENT_INVALID",
    ):
        validate_native_result_evidence(
            tmp_path,
            action_message_id="action-1",
            worker_id="developer-0",
            execution_generation=2,
            fencing_token="f" * 64,
            native_result_ref=native_ref,
            raw_envelope=b"complete",
        )


@pytest.mark.parametrize("receipt_state", ["missing", "altered"])
def test_bound_result_verification_rejects_missing_or_altered_receipt(
    tmp_path, receipt_state: str,
) -> None:
    payload = b'{"result":{"ok":true}}'
    native_ref, receipt_ref = _capture_bound(tmp_path, payload)
    receipt_path = tmp_path / receipt_ref
    if receipt_state == "missing":
        receipt_path.unlink()
    else:
        receipt_path.write_bytes(b'{"action_message_id":"other"}')

    with pytest.raises(
        NativeResultCaptureError,
        match="WORKER_NATIVE_RESULT_CONTENT_MISMATCH",
    ):
        verify_bound_native_result(
            tmp_path,
            action_message_id="action-1",
            worker_id="developer-0",
            execution_generation=2,
            fencing_token="f" * 64,
            native_result_ref=native_ref,
            raw_envelope=payload,
        )


def test_unbound_legacy_capture_preserves_original_envelope_bytes(tmp_path) -> None:
    native_ref = ".ae-state/host-runtime/native-results/legacy.json"
    payload = b' { "result" : {"ok":true} }\n'

    capture_unbound_native_result(
        tmp_path, native_result_ref=native_ref, raw_envelope=payload,
    )

    assert (tmp_path / native_ref).read_bytes() == payload
