"""宿主租约模块边界回归。"""

from __future__ import annotations


def test_runtime_driver_reexports_the_canonical_lease_types() -> None:
    from auto_engineering.host import host_run_lease, runtime_driver

    assert runtime_driver.HostRunLease is host_run_lease.HostRunLease
    assert runtime_driver.HostRunLeaseError is host_run_lease.HostRunLeaseError
    assert runtime_driver.HostRunLeaseStore is host_run_lease.HostRunLeaseStore
    assert runtime_driver.fencing_token_for is host_run_lease.fencing_token_for
    assert runtime_driver.host_build_id_from_action is host_run_lease.host_build_id_from_action


def test_clear_if_matches_normalizes_legacy_empty_fencing_token(tmp_path) -> None:
    from auto_engineering.host.host_run_lease import HostRunLease, HostRunLeaseStore

    store = HostRunLeaseStore(tmp_path)
    legacy_lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="codex",
        host_session_id="session-1",
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
    )
    store.save(legacy_lease)

    assert store.clear_if_matches(legacy_lease) is True
    assert store.load() is None
