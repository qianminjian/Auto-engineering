"""Worker 私有 artifact 修复的单一 Host 边界。"""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from auto_engineering.host.native_result_capture import (
    NativeResultCaptureError,
    verify_bound_native_result,
)
from auto_engineering.host.path_contract import (
    worker_native_result_path,
    worker_outcome_path,
)
from auto_engineering.host.worker_evidence import (
    HostEvidenceValidationError,
    _atomic_write_bytes,
    _canonical_bytes,
    _native_business_artifact,
)
from auto_engineering.host.worker_execution_binding import (
    resolve_worker_execution_binding,
)
from auto_engineering.host.worker_native_result_parser import load_native_worker_json


def path_has_symlink_component(project_root: Path, path: Path | str) -> bool:
    """检查项目根内的词法路径本身及父目录是否包含符号链接。"""

    root = project_root.resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        return True
    if not relative.parts or ".." in relative.parts:
        return True
    current = root
    for part in relative.parts:
        current /= part
        try:
            if current.is_symlink():
                return True
        except OSError:
            return True
    return False


def bound_native_business_is_valid(
    *,
    project_root: Path,
    invocation: Any,
    template: Mapping[str, Any] | None,
    action: Mapping[str, Any] | None = None,
) -> bool:
    """只读判断绑定 native result 是否能修复私有 artifact。"""

    return bound_native_business_rejection_reason(
        project_root=project_root,
        invocation=invocation,
        template=template,
        action=action,
    ) is None


def bound_native_business_rejection_reason(
    *,
    project_root: Path,
    invocation: Any,
    template: Mapping[str, Any] | None,
    action: Mapping[str, Any] | None = None,
) -> str | None:
    """返回采用原生业务结果失败的稳定原因码；None 表示全部校验通过。"""

    native_ref = (
        template.get("native_result_path")
        if isinstance(template, Mapping)
        else None
    )
    if not isinstance(native_ref, str) or not native_ref:
        return "WORKER_NATIVE_RESULT_PATH_MISSING"
    if not bound_native_result_path_is_valid(
        action=action,
        template=template,
        worker_id=invocation.worker_id,
        native_ref=native_ref,
    ):
        return "WORKER_NATIVE_RESULT_BINDING_INVALID"
    message_id: str | None = None
    generation: int | None = None
    fencing_token: str | None = None
    if action is not None:
        message_id = action.get("message_id")
        if not isinstance(message_id, str) or not message_id:
            return "WORKER_NATIVE_RESULT_BINDING_INVALID"
        try:
            generation, fencing_token = resolve_worker_execution_binding(
                action, template, invocation.worker_id
            )
        except HostEvidenceValidationError as exc:
            return exc.violations[0].partition(":")[0]
        if generation is not None:
            if native_ref != worker_native_result_path(
                message_id, invocation.worker_id, generation
            ):
                return "WORKER_NATIVE_RESULT_BINDING_INVALID"
            if invocation.outcome_path != worker_outcome_path(
                message_id, invocation.worker_id, generation
            ):
                return "WORKER_NATIVE_RESULT_BINDING_INVALID"
    root = project_root.resolve()
    native_path = (root / native_ref).resolve()
    outcome_path = (root / invocation.outcome_path).resolve()
    if (
        path_has_symlink_component(root, native_ref)
        or path_has_symlink_component(root, invocation.outcome_path)
        or native_path in (root, outcome_path)
        or root not in native_path.parents
    ):
        return "WORKER_NATIVE_RESULT_PATH_INVALID"
    if not native_path.is_file():
        return "WORKER_NATIVE_RESULT_MISSING"
    try:
        raw_bytes = native_path.read_bytes()
    except OSError:
        return "WORKER_NATIVE_RESULT_READ_FAILED"
    if (
        isinstance(message_id, str)
        and isinstance(generation, int)
        and isinstance(fencing_token, str)
    ):
        try:
            verify_bound_native_result(
                root,
                action_message_id=message_id,
                worker_id=invocation.worker_id,
                execution_generation=generation,
                fencing_token=fencing_token,
                native_result_ref=native_ref,
                raw_envelope=raw_bytes,
            )
        except NativeResultCaptureError as exc:
            return str(exc).partition(":")[0]
    try:
        raw = load_native_worker_json(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "WORKER_NATIVE_RESULT_INVALID_JSON"
    native_status_value = raw.get("status") if isinstance(raw, Mapping) else None
    native_status = native_status_value if isinstance(native_status_value, str) else "completed"
    try:
        _native_business_artifact(
            raw,
            worker_id=invocation.worker_id,
            status=native_status,
        )
    except HostEvidenceValidationError as exc:
        return exc.violations[0].partition(":")[0]
    return None


def bound_native_result_path_is_valid(
    *,
    action: Mapping[str, Any] | None,
    template: Mapping[str, Any] | None,
    worker_id: str,
    native_ref: str,
) -> bool:
    """校验 native result 是否仍绑定当前 Action 的代际路径。

    历史无代际字段的测试/迁移输入保留旧的根路径兼容性；一旦 Action 声明
    generation 或 fencing，native 文件必须命中唯一的 message/worker/generation
    路径，并先经过统一的代际/fence 解析。仅“在项目根内且 JSON 合法”不构成
    当前 Action 的宿主证据。
    """

    if action is None:
        return True
    action_has_binding = (
        action.get("execution_generation") is not None
        or action.get("fencing_token") is not None
    )
    template_has_binding = isinstance(template, Mapping) and (
        template.get("execution_generation") is not None
        or template.get("fencing_token") is not None
    )
    if not action_has_binding and not template_has_binding:
        return True
    message_id = action.get("message_id")
    if not isinstance(message_id, str) or not message_id:
        return False
    try:
        generation, _fence = resolve_worker_execution_binding(
            action, template, worker_id
        )
    except HostEvidenceValidationError:
        return False
    if not isinstance(generation, int) or generation < 1:
        return False
    try:
        expected_ref = worker_native_result_path(message_id, worker_id, generation)
    except ValueError:
        return False
    return native_ref == expected_ref


def _create_quarantine_index(path: Path, payload: Mapping[str, Any]) -> None:
    """原子创建审计索引；重试只能复用完全相同的原始字节。"""

    encoded = _canonical_bytes(payload)
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
    except OSError as exc:
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_WRITE_FAILED",)
        ) from exc
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        with suppress(FileExistsError):
            os.link(temporary_name, path)
    except OSError as exc:
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_WRITE_FAILED",)
        ) from exc
    finally:
        try:
            os.unlink(temporary_name)
        except OSError as exc:
            raise HostEvidenceValidationError(
                ("WORKER_ARTIFACT_QUARANTINE_WRITE_FAILED",)
            ) from exc
    if path.is_symlink():
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_CONFLICT",)
        )
    try:
        existing = path.read_bytes()
    except OSError as exc:
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_READ_FAILED",)
        ) from exc
    if existing != encoded:
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_CONFLICT",)
        )


def quarantine_private_artifact(
    *,
    project_root: Path,
    action: Mapping[str, Any],
    worker_id: str,
    outcome_ref: str,
    raw_bytes: bytes | None,
    violations: Sequence[str],
    execution_generation: int | None,
    fencing_token: str | None,
    source_path: Path | None = None,
) -> None:
    """将原私有 artifact 移入绑定的隔离区并写入幂等索引。

    ``source_path`` 由 repair 调用方传入时，原文件会被原子移动到隔离区；
    没有 source 的调用仍只物化原始字节和索引，供独立边界测试或已完成
    隔离后的重复记录使用。canonical outcome path 不会被 quarantine 占用，
    后续重复 recovery 可以从绑定 native result 重新物化它。
    """

    message_id = action.get("message_id")
    if not isinstance(message_id, str) or not message_id or raw_bytes is None:
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_BINDING_INVALID",)
        )
    digest = hashlib.sha256(raw_bytes).hexdigest()
    safe_worker = "".join(
        char if char.isalnum() or char in {"-", "_"} else "_"
        for char in worker_id
    )
    action_key = hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:24]
    generation = (
        str(execution_generation)
        if isinstance(execution_generation, int)
        else "unbound"
    )
    fence_key = (
        hashlib.sha256(fencing_token.encode("utf-8")).hexdigest()[:16]
        if isinstance(fencing_token, str) and fencing_token
        else "unbound"
    )
    root = project_root.resolve()
    quarantine_parent = (
        root / ".ae-state/host-runtime/worker-outcome-quarantine"
    )
    if root not in quarantine_parent.resolve().parents:
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_PATH_OUTSIDE_ROOT",)
        )
    if path_has_symlink_component(root, quarantine_parent):
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_PATH_SYMLINK",)
        )
    quarantine_parent.mkdir(parents=True, exist_ok=True)
    if root not in quarantine_parent.resolve().parents:
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_PATH_OUTSIDE_ROOT",)
        )
    quarantine_path = (
        quarantine_parent
        / f"{action_key}-{safe_worker}-g{generation}-f{fence_key}-{digest[:16]}.json"
    )
    quarantined_bytes_path = quarantine_path.with_suffix(".artifact")
    if quarantined_bytes_path.is_symlink():
        raise HostEvidenceValidationError(
            ("WORKER_ARTIFACT_QUARANTINE_CONFLICT",)
        )
    if source_path is not None:
        root = project_root.resolve()
        if path_has_symlink_component(root, source_path):
            raise HostEvidenceValidationError(
                ("WORKER_ARTIFACT_QUARANTINE_SOURCE_SYMLINK",)
            )
        source = source_path.resolve()
        if source == root or root not in source.parents:
            raise HostEvidenceValidationError(
                ("WORKER_ARTIFACT_QUARANTINE_SOURCE_INVALID",)
            )
        try:
            if source.is_file():
                if source.read_bytes() != raw_bytes:
                    raise HostEvidenceValidationError(
                        ("WORKER_ARTIFACT_QUARANTINE_RACE",)
                    )
                # 归档目标可能已由同一 Action 的前一次尝试创建。不能用
                # replace 覆盖它，否则冲突证据会在校验前被销毁。
                try:
                    os.link(source, quarantined_bytes_path)
                except FileExistsError:
                    if quarantined_bytes_path.is_symlink():
                        raise HostEvidenceValidationError(
                            ("WORKER_ARTIFACT_QUARANTINE_CONFLICT",)
                        ) from None
                else:
                    source.unlink()
        except OSError as exc:
            raise HostEvidenceValidationError(
                ("WORKER_ARTIFACT_QUARANTINE_WRITE_FAILED",)
            ) from exc
    elif not quarantined_bytes_path.is_file():
        _atomic_write_bytes(quarantined_bytes_path, raw_bytes)
    if quarantined_bytes_path.is_file():
        try:
            if quarantined_bytes_path.read_bytes() != raw_bytes:
                raise HostEvidenceValidationError(
                    ("WORKER_ARTIFACT_QUARANTINE_CONFLICT",)
                )
        except OSError as exc:
            raise HostEvidenceValidationError(
                ("WORKER_ARTIFACT_QUARANTINE_READ_FAILED",)
            ) from exc
    _create_quarantine_index(
        quarantine_path,
        {
            "schema_version": "1.0",
            "status": "quarantined",
            "reason": "private_artifact_repaired_from_bound_native_result",
            "action_message_id": message_id,
            "worker_id": worker_id,
            "execution_generation": execution_generation,
            "fencing_token": fencing_token,
            "source_path": outcome_ref,
            "quarantined_artifact_ref": str(
                quarantined_bytes_path.relative_to(project_root.resolve())
            ),
            "artifact_sha256": digest,
            "violations": list(violations),
        },
    )


__all__ = [
    "bound_native_business_is_valid",
    "bound_native_result_path_is_valid",
    "path_has_symlink_component",
    "quarantine_private_artifact",
]
