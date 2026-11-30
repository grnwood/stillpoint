from __future__ import annotations

from pathlib import Path

from sp.app.quickcapture_common import QUICK_CAPTURE_SECTION_TITLE


def test_capture_to_files_custom_page_creates_missing_folder(tmp_path: Path, monkeypatch) -> None:
    from sp.app import quickcapture

    monkeypatch.setattr(quickcapture.config, "init_settings", lambda: None)
    monkeypatch.setattr(quickcapture.config, "set_active_vault", lambda _path: None)

    rel_path = quickcapture._capture_to_files(tmp_path, "custom", ":INBOX", "idea one")

    assert rel_path == "/INBOX/INBOX.md"
    target = tmp_path / "INBOX" / "INBOX.md"
    assert target.exists()
    content = target.read_text(encoding="utf-8")
    assert QUICK_CAPTURE_SECTION_TITLE in content
    assert "idea one" in content


def test_capture_to_files_result_can_be_undone(tmp_path: Path, monkeypatch) -> None:
    from sp.app import quickcapture

    monkeypatch.setattr(quickcapture.config, "init_settings", lambda: None)
    monkeypatch.setattr(quickcapture.config, "set_active_vault", lambda _path: None)
    monkeypatch.setattr(quickcapture.config, "remove_quick_capture_history", lambda _capture_id: None)

    receipt = quickcapture._capture_to_files_result(tmp_path, "custom", ":INBOX", "temporary idea")
    target = tmp_path / "INBOX" / "INBOX.md"
    assert "temporary idea" in target.read_text(encoding="utf-8")

    result = quickcapture._undo_file_capture(receipt["id"])

    assert result == {"ok": True, "path": "/INBOX/INBOX.md"}
    assert target.read_text(encoding="utf-8") == "# INBOX\n\n"


def test_capture_to_files_custom_page_creates_missing_folder_lite(tmp_path: Path, monkeypatch) -> None:
    from sp.app import quickcapture_lite

    monkeypatch.setattr(quickcapture_lite.config, "init_settings", lambda: None)
    monkeypatch.setattr(quickcapture_lite.config, "set_active_vault", lambda _path: None)

    rel_path = quickcapture_lite._capture_to_files(tmp_path, "custom", ":INBOX", "idea two")

    assert rel_path == "/INBOX/INBOX.md"
    target = tmp_path / "INBOX" / "INBOX.md"
    assert target.exists()
    content = target.read_text(encoding="utf-8")
    assert QUICK_CAPTURE_SECTION_TITLE in content
    assert "idea two" in content


def test_quickcapture_resolves_homebase_ref_to_local_path(monkeypatch) -> None:
    from sp.app import quickcapture

    homebase_ref = "homebase::https://server::vault123::/vaults/hybrid"
    monkeypatch.setattr(
        quickcapture.config,
        "load_homebase_vault_profiles",
        lambda: [{"id": homebase_ref, "path": "/vaults/hybrid"}],
    )
    monkeypatch.setattr(quickcapture.config, "load_quick_capture_vault", lambda: None)
    monkeypatch.setattr(quickcapture.config, "load_last_vault", lambda: None)

    resolved = quickcapture._resolve_vault_path(homebase_ref)
    assert resolved == Path("/vaults/hybrid").resolve()


def test_quickcapture_uses_configured_homebase_ref(monkeypatch) -> None:
    from sp.app import quickcapture

    homebase_ref = "homebase::https://server::vault123::/vaults/hybrid"
    monkeypatch.setattr(
        quickcapture.config,
        "load_homebase_vault_profiles",
        lambda: [{"id": homebase_ref, "path": "/vaults/hybrid"}],
    )
    monkeypatch.setattr(quickcapture.config, "load_quick_capture_vault", lambda: homebase_ref)
    monkeypatch.setattr(quickcapture.config, "load_last_vault", lambda: None)

    resolved = quickcapture._resolve_vault_path(None)
    assert resolved == Path("/vaults/hybrid").resolve()


def test_quickcapture_lite_resolves_configured_homebase_ref(monkeypatch) -> None:
    from sp.app import quickcapture_lite

    homebase_ref = "homebase::https://server::vault123::/vaults/hybrid"
    monkeypatch.setattr(
        quickcapture_lite.config,
        "load_homebase_vault_profiles",
        lambda: [{"id": homebase_ref, "path": "/vaults/hybrid"}],
    )
    monkeypatch.setattr(quickcapture_lite.config, "load_quick_capture_vault", lambda: homebase_ref)
    monkeypatch.setattr(quickcapture_lite.config, "load_last_vault", lambda: None)

    resolved = quickcapture_lite._resolve_local_vault_path(None)
    assert resolved == "/vaults/hybrid"


def test_quickcapture_lite_vault_options_include_homebase_profiles(monkeypatch) -> None:
    from sp.app import quickcapture_lite

    monkeypatch.setattr(quickcapture_lite.config, "load_quick_capture_vault", lambda: None)
    monkeypatch.setattr(quickcapture_lite.config, "load_last_vault", lambda: None)
    monkeypatch.setattr(quickcapture_lite.config, "load_known_vaults", lambda: [])
    monkeypatch.setattr(
        quickcapture_lite.config,
        "load_homebase_vault_profiles",
        lambda: [{"id": "homebase::x::v::/vaults/hybrid", "name": "Hybrid Vault", "path": "/vaults/hybrid"}],
    )

    options = quickcapture_lite._local_vault_options()
    assert any(opt.get("path") == "/vaults/hybrid" for opt in options)


def test_quickcapture_lite_uses_destination_selected_in_overlay(tmp_path: Path, monkeypatch) -> None:
    from sp.app import quickcapture_lite

    selected = {"label": "Projects", "page_mode": "custom", "page_ref": ":Projects"}
    captures: list[tuple[str, str | None]] = []
    monkeypatch.setattr(quickcapture_lite.config, "init_settings", lambda: None)
    monkeypatch.setattr(quickcapture_lite, "_show_overlay_via_api", lambda _base, _token: False)
    monkeypatch.setattr(quickcapture_lite, "_resolve_local_vault_path", lambda _vault: str(tmp_path))
    monkeypatch.setattr(quickcapture_lite, "_resolve_page_mode", lambda _page: ("today", None))
    monkeypatch.setattr(quickcapture_lite, "_local_vault_options", lambda: [])
    monkeypatch.setattr(quickcapture_lite.config, "load_quick_capture_history", lambda: [])
    monkeypatch.setattr(
        quickcapture_lite,
        "_prompt_overlay",
        lambda **_kwargs: ("file this", [], str(tmp_path), selected),
    )
    monkeypatch.setattr(
        quickcapture_lite,
        "_capture_to_files",
        lambda _root, mode, ref, _text, _attachments: captures.append((mode, ref)),
    )

    assert quickcapture_lite.run_quick_capture_lite(vault=None, page=None, text=None) == 0
    assert captures == [("custom", ":Projects")]


def test_quickcapture_lite_overlay_saves_before_reporting_success(
    tmp_path: Path, monkeypatch
) -> None:
    from sp.app import quickcapture_lite

    recorded_history: list[dict] = []
    monkeypatch.setattr(quickcapture_lite.config, "init_settings", lambda: None)
    monkeypatch.setattr(quickcapture_lite.config, "set_active_vault", lambda _path: None)
    monkeypatch.setattr(
        quickcapture_lite.config,
        "add_quick_capture_history",
        lambda receipt: recorded_history.append(dict(receipt)),
    )

    receipt = quickcapture_lite._submit_local_capture(
        fallback_vault=str(tmp_path),
        text="saved synchronously",
        attachments=[],
        selected_vault=str(tmp_path),
        destination={"label": "INBOX", "page_mode": "custom", "page_ref": ":INBOX"},
    )

    assert receipt["ok"] is True
    assert receipt["destination"] == f"INBOX — {tmp_path.name}"
    assert receipt["vault_path"] == str(tmp_path)
    assert "saved synchronously" in (tmp_path / "INBOX" / "INBOX.md").read_text(
        encoding="utf-8"
    )
    assert recorded_history == [receipt]


def test_quickcapture_lite_overlay_reports_write_failure(tmp_path: Path, monkeypatch) -> None:
    from sp.app import quickcapture_lite

    monkeypatch.setattr(
        quickcapture_lite,
        "_capture_to_files_result",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(FileNotFoundError("vault missing")),
    )

    receipt = quickcapture_lite._submit_local_capture(
        fallback_vault=str(tmp_path),
        text="do not claim success",
        attachments=[],
        selected_vault=None,
        destination={"label": "Today", "page_mode": "today", "page_ref": None},
    )

    assert receipt["ok"] is False
    assert "vault missing" in receipt["error"]


def test_quickcapture_lite_delegates_to_running_app_before_resolving_vault(monkeypatch) -> None:
    from sp.app import quickcapture_lite

    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(quickcapture_lite.config, "init_settings", lambda: None)
    monkeypatch.setattr(quickcapture_lite, "_default_api_base", lambda: "http://127.0.0.1:8765")
    monkeypatch.setattr(quickcapture_lite, "_load_local_ui_token", lambda: "token")
    monkeypatch.setattr(
        quickcapture_lite,
        "_show_overlay_via_api",
        lambda base, token: calls.append((base, token)) or True,
    )
    monkeypatch.setattr(
        quickcapture_lite,
        "_resolve_local_vault_path",
        lambda _vault: (_ for _ in ()).throw(AssertionError("vault fallback should not run")),
    )

    assert quickcapture_lite.run_quick_capture_lite(vault=None, page=None, text=None) == 0
    assert calls == [("http://127.0.0.1:8765", "token")]


def test_quickcapture_fallback_uses_destination_selected_in_overlay(
    tmp_path: Path, monkeypatch
) -> None:
    from sp.app import quickcapture

    selected = {"label": "Projects", "page_mode": "custom", "page_ref": ":Projects"}
    captures: list[tuple[str, str | None]] = []
    monkeypatch.setattr(quickcapture.config, "init_settings", lambda: None)
    monkeypatch.setattr(quickcapture, "_parse_hotkey_text", lambda _text: None)
    monkeypatch.setattr(quickcapture, "_resolve_page_mode", lambda _page: ("today", None))
    monkeypatch.setattr(quickcapture, "_show_overlay_via_api", lambda _base, _token: False)
    monkeypatch.setattr(quickcapture.config, "load_quick_capture_history", lambda: [])
    monkeypatch.setattr(
        quickcapture,
        "_prompt_overlay",
        lambda **_kwargs: ("file this", [], selected),
    )
    monkeypatch.setattr(quickcapture, "_resolve_vault_path", lambda _vault: tmp_path)
    monkeypatch.setattr(quickcapture, "_capture_via_api", lambda _base, _token, _payload: False)
    monkeypatch.setattr(
        quickcapture,
        "_capture_to_files",
        lambda _root, mode, ref, _text, _attachments: captures.append((mode, ref)),
    )

    assert quickcapture.run_quick_capture(vault=None, page=None, text=None) == 0
    assert captures == [("custom", ":Projects")]


def test_in_app_overlay_restores_selected_vault_and_saves_there(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMainWindow

    from sp.app import config
    from sp.app.ui.main_window import MainWindow
    from sp.app.ui.quick_capture_overlay import QuickCaptureOverlay
    from sp.app import quick_capture_companion

    def inline_test_window(owner, state, *, capture, undo, open_capture, select_vault):
        overlay = QuickCaptureOverlay(parent=None, on_capture=lambda *args: None,
            on_capture_with_destination=capture, on_undo=undo, on_open_capture=open_capture,
            **state["options"])
        overlay.vault_combo.activated.connect(lambda: select_vault(overlay.vault_combo.currentData()))
        return overlay
    monkeypatch.setattr(quick_capture_companion, "QuickCaptureCompanion", inline_test_window)

    class CaptureWindow(QMainWindow):
        _show_quick_capture_overlay = MainWindow._show_quick_capture_overlay
        _quick_capture_targets = MainWindow._quick_capture_targets
        _resolve_quick_capture_target = MainWindow._resolve_quick_capture_target
        _decode_vault_ref = MainWindow._decode_vault_ref
        _quick_capture_vault_name = MainWindow._quick_capture_vault_name
        _submit_quick_capture = MainWindow._submit_quick_capture
        _quick_capture_fail = MainWindow._quick_capture_fail

        def _open_quick_capture_receipt(self, _receipt):
            pass

    first = tmp_path / "First"
    second = tmp_path / "Second"
    first.mkdir()
    second.mkdir()
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "config.json")
    config.remember_vault(str(second))
    config.save_quick_capture_page_mode("custom")
    config.save_quick_capture_custom_page(":INBOX")
    window = CaptureWindow()
    window.vault_root = str(first)
    window._remote_mode = False
    window._read_only = False
    assert not window.isVisible()

    window._show_quick_capture_overlay()
    overlay = qapp._stillpoint_quick_capture_overlay
    assert overlay.isVisible()
    assert overlay.vault_combo.currentData() == str(first)
    overlay.vault_combo.setCurrentIndex(overlay.vault_combo.findData(str(second)))
    overlay.vault_combo.activated.emit(overlay.vault_combo.currentIndex())
    assert config.load_quick_capture_last_vault() == str(second)
    overlay.reject()

    window._show_quick_capture_overlay()
    overlay = qapp._stillpoint_quick_capture_overlay
    assert overlay.vault_combo.currentData() == str(second)
    window._show_quick_capture_overlay()
    assert qapp._stillpoint_quick_capture_overlay is overlay
    previous_vault = config.get_active_vault()
    overlay.input.setPlainText("A captured thought")
    overlay._capture(close_after=True)
    assert qapp._stillpoint_quick_capture_overlay is None
    assert "A captured thought" in (second / "INBOX" / "INBOX.md").read_text(encoding="utf-8")
    assert not (first / "INBOX").exists()
    assert config.get_active_vault() == previous_vault
