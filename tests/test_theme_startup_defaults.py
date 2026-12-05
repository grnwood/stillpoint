from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette

from sp.app import main as app_main
from sp.app.ui import theme


def test_ensure_user_theme_files_seeds_missing_files_in_existing_dir(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(app_main.Path, "home", lambda: tmp_path)
    # PyInstaller places the entry-point script at the bundle root, while
    # packaged modules and theme data retain their sp/app paths.
    monkeypatch.setattr(app_main, "__file__", str(tmp_path / "_internal" / "main.py"))
    theme_dir = tmp_path / ".stillpoint" / "themes"
    theme_dir.mkdir(parents=True, exist_ok=True)

    sentinel = '{"name":"custom-dark"}'
    dark_path = theme_dir / "dark-theme.json"
    dark_path.write_text(sentinel, encoding="utf-8")

    copied = app_main._ensure_user_theme_files()
    assert copied is True
    assert dark_path.read_text(encoding="utf-8") == sentinel
    assert {
        "light-theme.json",
        "aurora-borealis.json",
        "neon-lagoon.json",
        "sakura-night.json",
        "citrus-pop.json",
    }.issubset({path.name for path in theme_dir.iterdir()})

    copied_again = app_main._ensure_user_theme_files()
    assert copied_again is False


def test_apply_startup_theme_defaults_sets_os_theme_when_preference_is_default(qapp, monkeypatch) -> None:
    monkeypatch.setattr(app_main, "_detect_light_color_scheme", lambda _app: (True, "test"))
    monkeypatch.setattr(app_main, "_ensure_user_theme_files", lambda: True)
    monkeypatch.setattr(app_main.config, "load_theme_preference", lambda: "default")

    saved: list[str] = []
    monkeypatch.setattr(app_main.config, "save_theme_preference", lambda value: saved.append(value))
    monkeypatch.setattr(app_main, "_startup", lambda _msg: None)

    app_main._apply_startup_theme_defaults(qapp)
    assert saved == ["light-theme.json"]


def test_apply_startup_theme_defaults_preserves_explicit_selection(qapp, monkeypatch) -> None:
    monkeypatch.setattr(app_main, "_detect_light_color_scheme", lambda _app: (False, "test"))
    monkeypatch.setattr(app_main, "_ensure_user_theme_files", lambda: True)
    monkeypatch.setattr(app_main.config, "load_theme_preference", lambda: "light-theme.json")

    saved: list[str] = []
    monkeypatch.setattr(app_main.config, "save_theme_preference", lambda value: saved.append(value))
    monkeypatch.setattr(app_main, "_startup", lambda _msg: None)

    app_main._apply_startup_theme_defaults(qapp)
    assert saved == []


def test_bundled_theme_loads_before_user_theme_seed(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(theme.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
        theme.config,
        "load_effective_theme_preference",
        lambda: "aurora-borealis.json",
    )
    monkeypatch.delenv("SP_FOLDER_NAVIGATOR_THEME_OVERRIDE", raising=False)

    theme.reload_theme()

    assert theme.theme_value("markdown_editor.base.bg") == "#071d27"
    assert theme.theme_value("folder_navigator.identity.accent") == "#22d3ee"
    theme.reload_theme()


@pytest.mark.parametrize(
    ("window_bg", "expected_scheme"),
    [("#ffffff", Qt.ColorScheme.Light), ("#161c24", Qt.ColorScheme.Dark)],
)
def test_apply_qt_palette_aligns_native_color_scheme(window_bg, expected_scheme, monkeypatch) -> None:
    values = {
        "markdown_editor.base.bg": window_bg,
        "markdown_editor.base.text": "#202020",
        "markdown_editor.base.selection_bg": "#4488cc",
        "markdown_editor.base.selection_text": "#ffffff",
        "page_editor_window.base.bg": window_bg,
    }
    monkeypatch.setattr(theme, "theme_value", lambda path, default=None: values.get(path, default))

    class _StyleHints:
        scheme = None

        def setColorScheme(self, scheme) -> None:
            self.scheme = scheme

    class _Application:
        def __init__(self) -> None:
            self.hints = _StyleHints()
            self.applied_palette = None

        def styleHints(self):
            return self.hints

        def palette(self):
            return QPalette()

        def setPalette(self, palette) -> None:
            self.applied_palette = palette

    app = _Application()

    theme.apply_qt_palette(app)

    assert app.hints.scheme == expected_scheme
    assert app.applied_palette.color(QPalette.ColorRole.Window).name() == window_bg


def test_shared_chrome_styles_use_quiet_tabs_and_tree_rows(qapp) -> None:
    tabs = theme.tab_widget_stylesheet(qapp, accent_color="#4f8f8b")
    tree = theme.tree_view_stylesheet(qapp, accent_color="#4f8f8b")
    status = theme.status_bar_stylesheet(qapp)
    expected_status_text = theme.theme_color(
        "ui.status_bar.text",
        theme.theme_value("markdown_editor.base.text"),
    ).name()

    assert "QTabWidget::pane { border: 1px solid" in tabs
    assert "border-bottom: 2px solid #4f8f8b" in tabs
    assert "QTabBar::tab { background: transparent" in tabs
    assert "; }}" not in tabs
    assert "QTreeView::item { padding: 3px 6px; border: 0" in tree
    assert "border-bottom: 1px solid" in tree
    assert "border-radius: 0" in tree
    assert f"color: {expected_status_text}" in status


def test_readable_rail_tabs_keep_hover_text_readable(qapp) -> None:
    tabs = theme.tab_widget_stylesheet(
        qapp,
        object_name="folderNavigatorEditors",
        accent_color="#4f8f8b",
        readable_rail_tabs=True,
    )
    hover_text = theme.chrome_colors(qapp, "#4f8f8b")["rail_inactive_text"]

    assert (
        "QTabWidget#folderNavigatorEditors QTabBar::tab:hover "
        f"{{ color: {hover_text}; }}"
    ) in tabs


def test_status_bar_inherits_partial_theme_override_editor_colors(qapp, monkeypatch) -> None:
    values = {
        "markdown_editor.base.bg": "#0d2b1f",
        "markdown_editor.base.text": "#d6f5d6",
        "ui.status_bar.horizontal_padding_px": 6,
        "ui.status_bar.vertical_padding_px": 2,
    }
    monkeypatch.setattr(theme, "theme_value", lambda path, default=None: values.get(path, default))

    status = theme.status_bar_stylesheet(qapp)

    assert "color: #d6f5d6" in status
    assert "background: #0d2b1f" in status


def test_vault_theme_refresh_restyles_existing_navigation_tree(
    main_window, monkeypatch, tmp_path
) -> None:
    theme_dir = tmp_path / ".stillpoint" / "themes"
    theme_dir.mkdir(parents=True)
    for name, background, text in (
        ("midnight-blue.json", "#0f172a", "#dbeafe"),
        ("ember-rose.json", "#211316", "#ffe3ea"),
    ):
        (theme_dir / name).write_text(
            json.dumps(
                {
                    "page_editor_window": {"base": {"bg": background}},
                    "markdown_editor": {"base": {"bg": background, "text": text}},
                }
            ),
            encoding="utf-8",
        )

    selected_theme = "midnight-blue.json"
    monkeypatch.setattr(theme.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
        theme.config,
        "load_effective_theme_preference",
        lambda: selected_theme,
    )
    monkeypatch.delenv("SP_FOLDER_NAVIGATOR_THEME_OVERRIDE", raising=False)

    theme.reload_theme()
    main_window._apply_vault_accent_visuals()
    assert "background: #0f172a" in main_window.tree_view.styleSheet()
    assert "border-bottom: 1px solid" in main_window.tree_view.styleSheet()

    selected_theme = "ember-rose.json"
    theme.reload_theme()
    main_window._apply_vault_accent_visuals()

    assert "background: #211316" in main_window.tree_view.styleSheet()
    assert "color: #ffe3ea" in main_window.tree_view.styleSheet()


def _write_template_tree(root: Path) -> None:
    (root / "Default.txt").write_text("default\n", encoding="utf-8")
    folder_template = root / "folders" / "Category" / "Template"
    folder_template.mkdir(parents=True, exist_ok=True)
    (folder_template / "template.txt").write_text("folder\n", encoding="utf-8")


def test_ensure_user_template_files_bootstraps_missing_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(app_main.Path, "home", lambda: tmp_path)
    bundled = tmp_path / "bundled_templates"
    bundled.mkdir(parents=True, exist_ok=True)
    _write_template_tree(bundled)
    monkeypatch.setattr(app_main, "_bundled_user_templates_dir", lambda: bundled)

    copied = app_main._ensure_user_template_files()

    user_templates = tmp_path / ".stillpoint" / "templates"
    assert copied is True
    assert (user_templates / "Default.txt").read_text(encoding="utf-8") == "default\n"
    assert (user_templates / "folders" / "Category" / "Template" / "template.txt").exists()


def test_ensure_user_template_files_bootstraps_empty_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(app_main.Path, "home", lambda: tmp_path)
    user_templates = tmp_path / ".stillpoint" / "templates"
    user_templates.mkdir(parents=True, exist_ok=True)
    bundled = tmp_path / "bundled_templates"
    bundled.mkdir(parents=True, exist_ok=True)
    _write_template_tree(bundled)
    monkeypatch.setattr(app_main, "_bundled_user_templates_dir", lambda: bundled)

    copied = app_main._ensure_user_template_files()

    assert copied is True
    assert (user_templates / "Default.txt").read_text(encoding="utf-8") == "default\n"


def test_ensure_user_template_files_preserves_non_empty_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(app_main.Path, "home", lambda: tmp_path)
    user_templates = tmp_path / ".stillpoint" / "templates"
    user_templates.mkdir(parents=True, exist_ok=True)
    sentinel = user_templates / "Custom.txt"
    sentinel.write_text("custom\n", encoding="utf-8")
    bundled = tmp_path / "bundled_templates"
    bundled.mkdir(parents=True, exist_ok=True)
    _write_template_tree(bundled)
    monkeypatch.setattr(app_main, "_bundled_user_templates_dir", lambda: bundled)

    copied = app_main._ensure_user_template_files()

    assert copied is False
    assert sentinel.read_text(encoding="utf-8") == "custom\n"
    assert not (user_templates / "Default.txt").exists()
