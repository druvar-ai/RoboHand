"""Regression tests for application-wide dark mode theme styling and defaults."""

from __future__ import annotations

from app.config import AppConfig
from ui.theme import DARK_PALETTE, get_palette, get_stylesheet, normalize_theme_name
from ui.windows.main_window import MainWindow


def test_default_theme_is_dark() -> None:
    cfg = AppConfig()
    assert cfg.theme == "dark"
    assert normalize_theme_name(cfg.theme) == "dark"
    assert get_palette("dark") is DARK_PALETTE


def test_dark_stylesheet_covers_core_widgets() -> None:
    qss = get_stylesheet("dark")
    for token in (
        "QMainWindow",
        "QDialog",
        "QMessageBox",
        "QLineEdit",
        "QPlainTextEdit",
        "QSpinBox",
        "QComboBox",
        "QSlider::groove:horizontal",
        "QSlider::sub-page:horizontal",
        "QSlider::handle:horizontal",
        "QScrollBar::handle:vertical",
        "QTableWidget",
        "QListWidget",
        "QMenu",
        "QToolTip",
        "QPushButton",
    ):
        assert token in qss, f"Missing dark QSS rule for {token}"
    assert DARK_PALETTE.main_bg == "#141416"
    assert DARK_PALETTE.primary_text == "#eceef1"


def test_main_window_applies_dark_theme_and_toggles_cleanly(qtbot, container) -> None:
    assert container.config.theme == "dark"
    win = MainWindow(container)
    qtbot.addWidget(win)
    assert "#141416" in win.styleSheet()
    win._toggle_theme()
    assert container.config.theme == "light_green"
    win._toggle_theme()
    assert container.config.theme == "dark"
    win.close()
