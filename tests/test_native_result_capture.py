"""原生 Worker 回包落盘路径身份回归。"""

from __future__ import annotations

import pytest

from auto_engineering.host.native_result_capture import (
    NativeResultCaptureError,
    capture_bound_native_result,
    capture_unbound_native_result,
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
