"""宿主运行租约的数据模型与原子存储。"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from auto_engineering.host import lease_lock
from auto_engineering.loop.execution_control import ExecutionControl


class HostRunLeaseError(ValueError):
    """运行租约缺失或与 Action 不一致。"""


def fencing_token_for(action_message_id: str, host_session_id: str, generation: int) -> str:
    return hashlib.sha256(
        f"{action_message_id}:{host_session_id}:{generation}".encode()
    ).hexdigest()


def host_build_id_from_action(action: Mapping[str, Any]) -> str | None:
    """Read the canonical engine build identity carried by a Host Action."""

    runtime_vector = action.get("runtime_vector")
    build_id = (
        runtime_vector.get("engine_build_id")
        if isinstance(runtime_vector, Mapping)
        else None
    )
    extensions = action.get("extensions")
    ae = extensions.get("ae") if isinstance(extensions, Mapping) else None
    if not isinstance(build_id, str) or not build_id.strip():
        runtime_revision = (
            ae.get("runtime_revision") if isinstance(ae, Mapping) else None
        )
        build_id = (
            runtime_revision.get("engine_build_id")
            if isinstance(runtime_revision, Mapping)
            else None
        )
    if not isinstance(build_id, str) or not build_id.strip():
        runtime = ae.get("runtime") if isinstance(ae, Mapping) else None
        build_id = runtime.get("build_id") if isinstance(runtime, Mapping) else None
    return build_id.strip() if isinstance(build_id, str) and build_id.strip() else None


def _resolve_fencing_token(
    *,
    action_message_id: str,
    host_session_id: str,
    generation: int,
    supplied: object,
    supplied_present: bool,
) -> str:
    """Return the identity-bound fence; reject explicit forged values."""

    expected = fencing_token_for(action_message_id, host_session_id, generation)
    # v1.0 callers could construct HostRunLease without the optional field,
    # which serializes as an empty string. Treat that legacy sentinel like a
    # missing value; any non-empty explicit value must still match exactly.
    if not supplied_present or supplied == "":
        return expected
    if (
        not isinstance(supplied, str)
        or len(supplied) != len(expected)
        or not hmac.compare_digest(supplied, expected)
    ):
        raise HostRunLeaseError("HOST_RUN_LEASE_FENCE_INVALID")
    return expected


@dataclass(frozen=True, slots=True)
class HostRunLease:
    """绑定一次宿主会话与一个 active Action 的不可变执行义务。"""

    schema_version: str
    thread_id: str
    action_message_id: str
    platform: str
    host_session_id: str
    build_id: str
    disposition: str
    continuation_required: bool
    yield_allowed: bool
    execution_generation: int = 1
    fencing_token: str = ""

    @classmethod
    def from_action(
        cls,
        action: Mapping[str, Any],
        *,
        platform: str,
        host_session_id: str,
    ) -> HostRunLease:
        thread_id = action.get("thread_id")
        message_id = action.get("message_id")
        if (
            not isinstance(thread_id, str)
            or not thread_id
            or not isinstance(message_id, str)
            or not message_id
            or not platform
            or not host_session_id
        ):
            raise HostRunLeaseError("HOST_RUN_LEASE_IDENTITY_INVALID")
        generation = action.get("execution_generation", 1)
        if (
            not isinstance(generation, int)
            or isinstance(generation, bool)
            or generation < 1
        ):
            raise HostRunLeaseError("HOST_RUN_LEASE_GENERATION_INVALID")
        fencing_token = _resolve_fencing_token(
            action_message_id=message_id,
            host_session_id=host_session_id,
            generation=generation,
            supplied=action.get("fencing_token"),
            supplied_present="fencing_token" in action,
        )
        extensions = action.get("extensions")
        ae = extensions.get("ae") if isinstance(extensions, Mapping) else None
        control_raw = ae.get("execution_control") if isinstance(ae, Mapping) else None
        if not isinstance(control_raw, Mapping):
            raise HostRunLeaseError("HOST_ACTION_EXECUTION_CONTROL_MISSING")
        control = ExecutionControl.from_dict(control_raw)
        build_id = host_build_id_from_action(action)
        if build_id is None:
            raise HostRunLeaseError("HOST_RUN_LEASE_BUILD_ID_MISSING")
        return cls(
            schema_version="1.0",
            thread_id=thread_id,
            action_message_id=message_id,
            platform=platform,
            host_session_id=host_session_id,
            build_id=build_id,
            disposition=control.disposition.value,
            continuation_required=control.continuation_required,
            yield_allowed=control.yield_allowed,
            execution_generation=generation,
            fencing_token=fencing_token,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> HostRunLease:
        expected = set(cls.__dataclass_fields__)
        optional = {"execution_generation", "fencing_token"}
        if set(value) - expected or (set(value) | optional) < expected:
            raise HostRunLeaseError("HOST_RUN_LEASE_FIELDS_INVALID")
        raw = dict(value)
        raw.setdefault("execution_generation", 1)
        generation = raw.get("execution_generation")
        if (
            not isinstance(generation, int)
            or isinstance(generation, bool)
            or generation < 1
        ):
            raise HostRunLeaseError("HOST_RUN_LEASE_GENERATION_INVALID")
        action_message_id = raw.get("action_message_id")
        host_session_id = raw.get("host_session_id")
        if not isinstance(action_message_id, str) or not isinstance(
            host_session_id, str
        ):
            raise HostRunLeaseError("HOST_RUN_LEASE_INVALID")
        raw["fencing_token"] = _resolve_fencing_token(
            action_message_id=action_message_id,
            host_session_id=host_session_id,
            generation=generation,
            supplied=raw.get("fencing_token"),
            supplied_present="fencing_token" in raw,
        )
        try:
            lease = cls(**raw)
        except TypeError as exc:
            raise HostRunLeaseError("HOST_RUN_LEASE_INVALID") from exc
        if (
            lease.schema_version != "1.0"
            or not all(
                isinstance(item, str) and item
                for item in (
                    lease.thread_id,
                    lease.action_message_id,
                    lease.platform,
                    lease.host_session_id,
                    lease.build_id,
                    lease.disposition,
                )
            )
            or not isinstance(lease.continuation_required, bool)
            or not isinstance(lease.yield_allowed, bool)
            or not isinstance(lease.execution_generation, int)
            or isinstance(lease.execution_generation, bool)
            or lease.execution_generation < 1
            or not isinstance(lease.fencing_token, str)
            or len(lease.fencing_token) != 64
        ):
            raise HostRunLeaseError("HOST_RUN_LEASE_INVALID")
        return lease

    def to_dict(self) -> dict[str, Any]:
        # Legacy callers may still construct a lease with the v1.0 empty-token
        # sentinel. Normalize it before persistence so Python readers and the
        # external watchdog observe the same canonical identity.
        payload = asdict(self)
        payload["fencing_token"] = _resolve_fencing_token(
            action_message_id=self.action_message_id,
            host_session_id=self.host_session_id,
            generation=self.execution_generation,
            supplied=self.fencing_token,
            supplied_present=True,
        )
        return payload


class HostRunLeaseStore:
    """在项目状态目录中原子保存当前宿主运行租约。"""

    def __init__(self, project_root: Path) -> None:
        self.path = project_root.resolve() / ".ae-state" / "host-runtime" / "active-lease.json"

    @contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        try:
            with lease_lock.exclusive_file_lock(self.path):
                yield
        except lease_lock.HostRuntimeLockTimeout as exc:
            raise HostRunLeaseError("HOST_RUNTIME_LOCK_TIMEOUT") from exc

    def save(self, lease: HostRunLease) -> None:
        with self._exclusive_lock():
            self._write_locked(lease)

    def restore_if_absent(self, lease: HostRunLease) -> bool:
        """只在租约缺失时恢复已验证的续跑租约，不覆盖其他执行者。"""

        canonical = HostRunLease.from_dict(lease.to_dict())
        with self._exclusive_lock():
            if self.path.is_symlink():
                raise HostRunLeaseError("HOST_RUN_LEASE_INVALID")
            current = self.load()
            if current is not None:
                if current == canonical:
                    return False
                raise HostRunLeaseError("HOST_RUN_LEASE_CONFLICT")
            self._write_locked(canonical)
            return True

    def _write_locked(self, lease: HostRunLease) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            lease.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".active-lease-",
            suffix=".json",
            dir=self.path.parent,
            text=True,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, self.path)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)

    def load(self) -> HostRunLease | None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, json.JSONDecodeError) as exc:
            raise HostRunLeaseError("HOST_RUN_LEASE_CORRUPT") from exc
        if not isinstance(raw, Mapping):
            raise HostRunLeaseError("HOST_RUN_LEASE_INVALID")
        return HostRunLease.from_dict(raw)

    def contains_identity(
        self,
        *,
        thread_id: str,
        action_message_id: str,
        host_session_id: str,
        build_id: str,
        platform: str,
        execution_generation: int,
        fencing_token: str,
    ) -> bool:
        """在租约锁内判断指定宿主执行身份是否仍持有活动租约。"""

        with self._exclusive_lock():
            current = self.load()
            return current is not None and (
                current.thread_id == thread_id
                and current.action_message_id == action_message_id
                and current.host_session_id == host_session_id
                and current.build_id == build_id
                and current.platform == platform
                and current.execution_generation == execution_generation
                and current.fencing_token == fencing_token
            )

    def clear(self) -> None:
        """关闭当前宿主执行义务，避免异常退出留下假活跃 lease。"""

        with self._exclusive_lock():
            try:
                self.path.unlink()
            except FileNotFoundError:
                return

    def clear_if_matches(self, expected: HostRunLease) -> bool:
        """仅清理仍由 expected 持有的 lease，避免误删后续会话租约。"""

        with self._exclusive_lock():
            canonical_expected = HostRunLease.from_dict(expected.to_dict())
            current = self.load()
            if current != canonical_expected:
                return False
            try:
                self.path.unlink()
            except FileNotFoundError:
                return False
            return True


__all__ = [
    "HostRunLease",
    "HostRunLeaseError",
    "HostRunLeaseStore",
    "fencing_token_for",
    "host_build_id_from_action",
]
