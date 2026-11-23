"""验证控制器存活检查只记录有限、不可冒充的失联信号。"""

from __future__ import annotations

from pathlib import Path

import auto_engineering.host.controller_liveness as controller_liveness


def test_live_controller_with_matching_identity_does_not_write_loss_marker(
    monkeypatch,
    tmp_path: Path,
) -> None:
    marker = tmp_path / "controller-lost.marker"
    monkeypatch.setattr(
        controller_liveness, "_expected_process_alive", lambda *_: True
    )
    monkeypatch.setattr(controller_liveness, "_alive", lambda *_: True)

    assert controller_liveness.controller_alive_or_record_loss(
        123, "linux:123:456", marker
    )
    assert not marker.exists()


def test_missing_expected_identity_records_controller_loss(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    marker = tmp_path / "controller-lost.marker"
    monkeypatch.setattr(
        controller_liveness, "_expected_process_alive", lambda *_: False
    )

    assert not controller_liveness.controller_alive_or_record_loss(
        123, "", marker
    )
    assert marker.read_text(encoding="ascii") == "HOST_ADAPTER_CONTROLLER_LOST\n"
    assert "HOST_ADAPTER_CONTROLLER_LOST:" in capsys.readouterr().err


def test_matching_identity_but_exited_controller_records_loss(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    marker = tmp_path / "controller-lost.marker"
    monkeypatch.setattr(
        controller_liveness, "_expected_process_alive", lambda *_: True
    )
    monkeypatch.setattr(controller_liveness, "_alive", lambda *_: False)

    assert not controller_liveness.controller_alive_or_record_loss(
        123, "linux:123:456", marker
    )
    assert marker.read_text(encoding="ascii") == "HOST_ADAPTER_CONTROLLER_LOST\n"
    assert "HOST_ADAPTER_CONTROLLER_LOST:" in capsys.readouterr().err


def test_missing_marker_path_reports_diagnostic_without_claiming_loss(
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(
        controller_liveness, "_expected_process_alive", lambda *_: False
    )

    assert not controller_liveness.controller_alive_or_record_loss(123, "id", None)
    assert "HOST_ADAPTER_CONTROLLER_MARKER_MISSING" in capsys.readouterr().err


def test_symlink_loss_marker_is_rejected_without_touching_target(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    target = tmp_path / "target"
    target.write_text("preserve", encoding="ascii")
    marker = tmp_path / "controller-lost.marker"
    marker.symlink_to(target)
    monkeypatch.setattr(
        controller_liveness, "_expected_process_alive", lambda *_: False
    )

    assert not controller_liveness.controller_alive_or_record_loss(123, "id", marker)
    assert target.read_text(encoding="ascii") == "preserve"
    assert "HOST_ADAPTER_CONTROLLER_MARKER_UNSAFE" in capsys.readouterr().err


def test_existing_loss_marker_is_preserved_and_not_rewritten(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    marker = tmp_path / "controller-lost.marker"
    marker.write_text("existing evidence\n", encoding="ascii")
    monkeypatch.setattr(
        controller_liveness, "_expected_process_alive", lambda *_: False
    )

    assert not controller_liveness.controller_alive_or_record_loss(123, "id", marker)
    assert marker.read_text(encoding="ascii") == "existing evidence\n"
    assert capsys.readouterr().err == ""


def test_marker_write_failure_reports_diagnostic_without_raising(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    marker = tmp_path / "missing-parent" / "controller-lost.marker"
    monkeypatch.setattr(
        controller_liveness, "_expected_process_alive", lambda *_: False
    )

    assert not controller_liveness.controller_alive_or_record_loss(123, "id", marker)
    assert "HOST_ADAPTER_CONTROLLER_MARKER_WRITE_FAILED" in capsys.readouterr().err
