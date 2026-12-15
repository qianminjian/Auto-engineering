"""为宿主捕获的原生 Worker 回包保存 Action/generation 内容回执。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from auto_engineering.host.path_contract import worker_native_result_path

_RECEIPT_SCHEMA = "1.0"


class NativeResultCaptureError(ValueError):
    """原生 Worker 回包与捕获回执不匹配。"""


def _target_path(project_root: Path, native_result_ref: str) -> Path:
    root = project_root.resolve()
    reference = Path(native_result_ref)
    if reference.is_absolute() or ".." in reference.parts or not reference.parts:
        raise NativeResultCaptureError("WORKER_NATIVE_RESULT_PATH_INVALID")
    target = root / reference
    current = root
    for part in reference.parts:
        current = current / part
        if current.is_symlink():
            raise NativeResultCaptureError("WORKER_NATIVE_RESULT_PATH_INVALID")
    resolved = target.resolve()
    if resolved == root or root not in resolved.parents:
        raise NativeResultCaptureError("WORKER_NATIVE_RESULT_PATH_INVALID")
    return resolved


def _write_once(path: Path, payload: bytes, *, conflict_code: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent,
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary_name, path)
        except FileExistsError:
            try:
                existing = path.read_bytes()
            except OSError as exc:
                raise NativeResultCaptureError(conflict_code) from exc
            if path.is_symlink() or existing != payload:
                raise NativeResultCaptureError(conflict_code) from None
    except OSError as exc:
        raise NativeResultCaptureError(conflict_code) from exc
    finally:
        try:
            Path(temporary_name).unlink(missing_ok=True)
        except OSError as exc:
            raise NativeResultCaptureError(conflict_code) from exc


def capture_bound_native_result(
    project_root: Path,
    *,
    action_message_id: str,
    worker_id: str,
    execution_generation: int,
    fencing_token: str,
    native_result_ref: str,
    raw_envelope: bytes,
) -> None:
    """只接受规范路径，并为首次捕获的精确字节创建不可变回执。"""

    if (
        not action_message_id
        or not worker_id
        or not isinstance(execution_generation, int)
        or isinstance(execution_generation, bool)
        or execution_generation < 1
        or not isinstance(fencing_token, str)
        or len(fencing_token) != 64
        or not isinstance(raw_envelope, bytes)
        or not raw_envelope.strip()
    ):
        raise NativeResultCaptureError("WORKER_NATIVE_RESULT_BINDING_INVALID")
    if native_result_ref != worker_native_result_path(
        action_message_id, worker_id, execution_generation,
    ):
        raise NativeResultCaptureError("WORKER_NATIVE_RESULT_PATH_INVALID")
    target = _target_path(project_root, native_result_ref)
    digest = hashlib.sha256(raw_envelope).hexdigest()
    receipt: dict[str, Any] = {
        "schema_version": _RECEIPT_SCHEMA,
        "action_message_id": action_message_id,
        "worker_id": worker_id,
        "execution_generation": execution_generation,
        "fencing_token": fencing_token,
        "content_sha256": digest,
    }
    receipt_bytes = json.dumps(
        receipt, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    _write_once(
        target, raw_envelope,
        conflict_code="WORKER_NATIVE_RESULT_CONFLICT",
    )
    _write_once(
        target.with_name(f"{target.name}.capture.json"), receipt_bytes,
        conflict_code="WORKER_NATIVE_RESULT_CAPTURE_CONFLICT",
    )


def capture_unbound_native_result(
    project_root: Path,
    *,
    native_result_ref: str,
    raw_envelope: bytes,
) -> None:
    """仅供无 generation 历史 Action 保持既有的项目内原样捕获兼容。"""

    target = _target_path(project_root, native_result_ref)
    if not raw_envelope.strip():
        raise NativeResultCaptureError("WORKER_NATIVE_RESULT_EMPTY")
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent,
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw_envelope)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
    except OSError as exc:
        raise NativeResultCaptureError("WORKER_NATIVE_RESULT_CAPTURE_FAILED") from exc
    finally:
        try:
            Path(temporary_name).unlink(missing_ok=True)
        except OSError as exc:
            raise NativeResultCaptureError("WORKER_NATIVE_RESULT_CAPTURE_FAILED") from exc


def verify_bound_native_result(
    project_root: Path,
    *,
    action_message_id: str,
    worker_id: str,
    execution_generation: int,
    fencing_token: str,
    native_result_ref: str,
    raw_envelope: bytes,
) -> None:
    """校验原始回包字节、receipt 内容及当前 Action/Worker 代际身份。"""

    target = _target_path(project_root, native_result_ref)
    receipt_path = target.with_name(f"{target.name}.capture.json")
    if receipt_path.is_symlink():
        raise NativeResultCaptureError("WORKER_NATIVE_RESULT_CONTENT_MISMATCH")
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NativeResultCaptureError(
            "WORKER_NATIVE_RESULT_CONTENT_MISMATCH"
        ) from exc
    expected = {
        "schema_version": _RECEIPT_SCHEMA,
        "action_message_id": action_message_id,
        "worker_id": worker_id,
        "execution_generation": execution_generation,
        "fencing_token": fencing_token,
        "content_sha256": hashlib.sha256(raw_envelope).hexdigest(),
    }
    if receipt != expected or native_result_ref != worker_native_result_path(
        action_message_id, worker_id, execution_generation,
    ):
        raise NativeResultCaptureError(
            "WORKER_NATIVE_RESULT_CONTENT_MISMATCH"
        )


def validate_native_result_evidence(
    project_root: Path,
    *,
    action_message_id: str,
    worker_id: str,
    execution_generation: int,
    fencing_token: str | None,
    native_result_ref: str,
    raw_envelope: bytes,
    require_receipt: bool = False,
) -> None:
    """旧 JSON 可兼容无回执；新版场景强制每份原生回包有绑定回执。"""

    if raw_envelope == b"completed":
        if not isinstance(fencing_token, str) or len(fencing_token) != 64:
            raise NativeResultCaptureError("WORKER_NATIVE_RESULT_CONTENT_MISMATCH")
        verify_bound_native_result(
            project_root,
            action_message_id=action_message_id,
            worker_id=worker_id,
            execution_generation=execution_generation,
            fencing_token=fencing_token,
            native_result_ref=native_result_ref,
            raw_envelope=raw_envelope,
        )
        return
    try:
        json.loads(raw_envelope.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NativeResultCaptureError("WORKER_NATIVE_RESULT_CONTENT_INVALID") from exc
    target = _target_path(project_root, native_result_ref)
    receipt_path = target.with_name(f"{target.name}.capture.json")
    if require_receipt or receipt_path.exists() or receipt_path.is_symlink():
        verify_bound_native_result(
            project_root,
            action_message_id=action_message_id,
            worker_id=worker_id,
            execution_generation=execution_generation,
            fencing_token=fencing_token or "",
            native_result_ref=native_result_ref,
            raw_envelope=raw_envelope,
        )


__all__ = [
    "NativeResultCaptureError",
    "capture_bound_native_result",
    "capture_unbound_native_result",
    "validate_native_result_evidence",
    "verify_bound_native_result",
]
