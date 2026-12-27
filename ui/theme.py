"""Centralized Light Green (default) and Dark QSS themes and palette tokens for HandWrite Studio."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ThemePalette:
    """Centralized semantic color palette."""

    name: str
    main_bg: str
    secondary_bg: str
    sidebar_bg: str
    card_bg: str
    primary_accent: str
    primary_accent_hover: str
    secondary_accent: str
    border: str
    primary_text: str
    secondary_text: str
    success: str
    warning: str
    error: str
    canvas_viewport_bg: str
    canvas_paper_bg: str
    canvas_grid: str
    canvas_stroke_ink: str
    canvas_diagram_ink: str
    canvas_pen_up: str


LIGHT_GREEN_PALETTE = ThemePalette(
    name="light_green",
    main_bg="#F1F8F0",
    secondary_bg="#E7F2E5",
    sidebar_bg="#DCEBDD",
    card_bg="#FFFFFF",
    primary_accent="#4F8F62",
    primary_accent_hover="#3F7A51",
    secondary_accent="#79A985",
    border="#C7DDC8",
    primary_text="#203328",
    secondary_text="#5B7160",
    success="#398354",
    warning="#B78135",
    error="#B94D4D",
    canvas_viewport_bg="#E7F2E5",
    canvas_paper_bg="#FFFFFF",
    canvas_grid="#C7DDC8",
    canvas_stroke_ink="#1D3E2B",
    canvas_diagram_ink="#2A6240",
    canvas_pen_up="#B78135",
)

DARK_PALETTE = ThemePalette(
    name="dark",
    main_bg="#141416",
    secondary_bg="#1e1e22",
    sidebar_bg="#18181b",
    card_bg="#202024",
    primary_accent="#3b82f6",
    primary_accent_hover="#60a5fa",
    secondary_accent="#34343a",
    border="#34343a",
    primary_text="#eceef1",
    secondary_text="#a1a6b0",
    success="#22c55e",
    warning="#f59e0b",
    error="#ef4444",
    canvas_viewport_bg="#1a1a1e",
    canvas_paper_bg="#ffffff",
    canvas_grid="#3f3f46",
    canvas_stroke_ink="#1e293b",
    canvas_diagram_ink="#0f766e",
    canvas_pen_up="#f97316",
)


def _build_stylesheet(p: ThemePalette, *, is_light: bool) -> str:
    input_bg = p.card_bg if is_light else "#16161a"
    alt_row = p.secondary_bg if is_light else "#1b1b1f"
    hover_nav = p.secondary_bg if is_light else "#26262b"
    sec_btn_bg = p.secondary_bg if is_light else "#2a2a30"
    sec_btn_hover = p.secondary_accent if is_light else "#3a3a42"
    sec_btn_text = p.primary_text if is_light else "#eceef1"
    group_title_color = p.primary_accent if is_light else "#93c5fd"
    disabled_bg = p.border if is_light else "#27272c"
    disabled_fg = p.secondary_text if is_light else "#6b7280"

    return f"""
QMainWindow, QWidget, QDialog {{
    background-color: {p.main_bg};
    color: {p.primary_text};
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 13px;
}}
QMenuBar {{
    background-color: {p.sidebar_bg};
    color: {p.primary_text};
    border-bottom: 1px solid {p.border};
    padding: 2px 4px;
}}
QMenuBar::item {{
    background: transparent;
    padding: 5px 10px;
    border-radius: 4px;
}}
QMenuBar::item:selected {{
    background-color: {p.secondary_bg};
}}
QMenu {{
    background-color: {p.card_bg};
    color: {p.primary_text};
    border: 1px solid {p.border};
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 20px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {p.primary_accent};
    color: #FFFFFF;
}}
QToolTip {{
    background-color: {p.card_bg};
    color: {p.primary_text};
    border: 1.5px solid {p.primary_accent};
    padding: 6px 10px;
    border-radius: 6px;
    font-size: 12px;
}}
#Sidebar {{
    background-color: {p.sidebar_bg};
    border-right: 1px solid {p.border};
}}
#SidebarTitle {{
    color: {p.primary_text};
    font-size: 16px;
    font-weight: 700;
    padding: 12px 14px 4px 14px;
    background-color: transparent;
}}
#SidebarSubtitle {{
    color: {p.secondary_text};
    font-size: 11px;
    padding: 0 14px 10px 14px;
    background-color: transparent;
}}
QListWidget#NavList {{
    background-color: transparent;
    border: none;
    outline: none;
    padding: 4px 8px;
}}
QListWidget#NavList::item {{
    padding: 8px 12px;
    margin: 2px 0;
    border-radius: 6px;
    color: {p.primary_text};
}}
QListWidget#NavList::item:hover {{
    background-color: {hover_nav};
}}
QListWidget#NavList::item:selected {{
    background-color: {p.primary_accent};
    color: #FFFFFF;
    font-weight: 600;
}}
QGroupBox, QFrame#Card, QFrame#CardFrame {{
    background-color: {p.card_bg};
    border: 1px solid {p.border};
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px;
}}
QFrame#NavToolbar {{
    background-color: {p.secondary_bg};
    border-bottom: 1px solid {p.border};
}}
QLabel#StepIndicator {{
    color: {p.primary_text};
    font-weight: 600;
    padding: 2px 8px;
    background-color: transparent;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: {group_title_color};
    font-weight: 600;
    background-color: {p.card_bg};
}}
QLabel {{
    background-color: transparent;
}}
QPushButton {{
    background-color: {p.primary_accent};
    color: #FFFFFF;
    border: 1px solid {p.primary_accent_hover};
    border-radius: 5px;
    padding: 6px 13px;
    min-height: 20px;
    font-weight: 600;
    text-align: center;
}}
QPushButton:hover {{
    background-color: {p.primary_accent_hover};
    border: 1px solid {p.primary_accent_hover};
}}
QPushButton:pressed {{
    background-color: {"#2F6340" if is_light else "#1d4ed8"};
    border: 1px solid {"#255033" if is_light else "#1e40af"};
}}
QPushButton:focus {{
    border: 2px solid {"#1D3E2B" if is_light else "#93c5fd"};
    outline: none;
}}
QPushButton:checked {{
    background-color: {"#2F6340" if is_light else "#1d4ed8"};
    border: 1px solid {"#1D3E2B" if is_light else "#93c5fd"};
    color: #FFFFFF;
}}
QPushButton:disabled {{
    background-color: {disabled_bg};
    border: 1px solid {p.border};
    color: {disabled_fg};
}}
QPushButton[secondary="true"] {{
    background-color: {sec_btn_bg};
    color: {sec_btn_text};
    border: 1px solid {p.secondary_accent if is_light else p.border};
}}
QPushButton[secondary="true"]:hover {{
    background-color: {sec_btn_hover};
    border: 1px solid {p.primary_accent if is_light else "#64748b"};
    color: {"#FFFFFF" if is_light else sec_btn_text};
}}
QPushButton[secondary="true"]:pressed {{
    background-color: {p.primary_accent if is_light else "#1e293b"};
    border: 1px solid {p.primary_accent_hover if is_light else "#64748b"};
    color: #FFFFFF;
}}
QPushButton[secondary="true"]:checked {{
    background-color: {p.primary_accent};
    border: 1px solid {p.primary_accent_hover};
    color: #FFFFFF;
}}
QPushButton[secondary="true"]:focus {{
    border: 2px solid {p.primary_accent};
    outline: none;
}}
QPushButton[secondary="true"]:disabled {{
    background-color: {disabled_bg};
    border: 1px solid {p.border};
    color: {disabled_fg};
}}
QPushButton[danger="true"] {{
    background-color: {p.error};
    border: 1px solid {"#9A3B3B" if is_light else "#dc2626"};
    color: #FFFFFF;
}}
QPushButton[danger="true"]:hover {{
    background-color: {"#9A3B3B" if is_light else "#dc2626"};
    border: 1px solid {"#823131" if is_light else "#b91c1c"};
}}
QPushButton[danger="true"]:pressed {{
    background-color: {"#7E2E2E" if is_light else "#b91c1c"};
    border: 1px solid {"#662525" if is_light else "#991b1b"};
}}
QPushButton[danger="true"]:focus {{
    border: 2px solid {"#4A1717" if is_light else "#fca5a5"};
    outline: none;
}}
QPushButton[danger="true"]:disabled {{
    background-color: {disabled_bg};
    border: 1px solid {p.border};
    color: {disabled_fg};
}}
QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background-color: {input_bg};
    color: {p.primary_text};
    border: 1px solid {p.border};
    border-radius: 6px;
    padding: 6px 8px;
    selection-background-color: {p.primary_accent};
    selection-color: #FFFFFF;
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border: 1.5px solid {p.primary_accent};
}}
QComboBox::drop-down {{
    border: none;
    padding-right: 6px;
}}
QComboBox QAbstractItemView {{
    background-color: {p.card_bg};
    color: {p.primary_text};
    border: 1px solid {p.border};
    selection-background-color: {p.primary_accent};
    selection-color: #FFFFFF;
}}
QCheckBox, QRadioButton {{
    background-color: transparent;
    color: {p.primary_text};
    spacing: 6px;
}}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 15px;
    height: 15px;
    border: 1.5px solid {p.secondary_accent};
    border-radius: 3px;
    background-color: {p.card_bg};
}}
QRadioButton::indicator {{
    border-radius: 8px;
}}
QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
    background-color: {p.primary_accent};
    border-color: {p.primary_accent};
}}
QListWidget, QTableWidget, QTreeWidget {{
    background-color: {p.card_bg};
    alternate-background-color: {alt_row};
    color: {p.primary_text};
    border: 1px solid {p.border};
    border-radius: 6px;
    gridline-color: {p.border};
}}
QListWidget::item:selected, QTableWidget::item:selected, QTreeWidget::item:selected {{
    background-color: {p.primary_accent};
    color: #FFFFFF;
}}
QHeaderView::section {{
    background-color: {p.secondary_bg};
    color: {p.primary_text};
    padding: 6px;
    border: none;
    border-bottom: 1px solid {p.border};
    border-right: 1px solid {p.border};
    font-weight: 600;
}}
QTabWidget::pane {{
    border: 1px solid {p.border};
    border-radius: 6px;
    background-color: {p.card_bg};
}}
QTabBar::tab {{
    background-color: {p.secondary_bg};
    color: {p.secondary_text};
    border: 1px solid {p.border};
    border-bottom: none;
    padding: 7px 14px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 2px;
}}
QTabBar::tab:selected {{
    background-color: {p.card_bg};
    color: {p.primary_text};
    font-weight: 600;
    border-bottom: 2px solid {p.primary_accent};
}}
QProgressBar {{
    background-color: {p.secondary_bg};
    color: {p.primary_text};
    border: 1px solid {p.border};
    border-radius: 5px;
    text-align: center;
    height: 16px;
}}
QProgressBar::chunk {{
    background-color: {p.primary_accent};
    border-radius: 4px;
}}
QScrollArea {{
    border: none;
    background-color: transparent;
}}
QScrollBar:vertical, QScrollBar:horizontal {{
    background-color: {p.secondary_bg};
    border: none;
    width: 10px;
    height: 10px;
    border-radius: 5px;
}}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background-color: {p.secondary_accent};
    border-radius: 5px;
    min-height: 24px;
    min-width: 24px;
}}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{
    background-color: {p.secondary_text};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
    height: 0px;
    background: none;
}}
QSlider::groove:horizontal {{
    height: 6px;
    background: {p.secondary_bg};
    border: 1px solid {p.border};
    border-radius: 3px;
}}
QSlider::sub-page:horizontal {{
    background: {p.primary_accent};
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    background: {p.primary_text};
    border: 1.5px solid {p.primary_accent};
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 8px;
}}
QSlider::handle:horizontal:hover {{
    background: #FFFFFF;
    border-color: {p.primary_accent_hover};
}}
QSlider::handle:horizontal:disabled {{
    background: {disabled_bg};
    border-color: {p.border};
}}
QSplitter::handle {{
    background-color: {p.border};
}}
QMessageBox {{
    background-color: {p.main_bg};
    color: {p.primary_text};
}}
QToolTip {{
    background-color: {p.card_bg};
    color: {p.primary_text};
    border: 1px solid {p.border};
    padding: 4px 8px;
    border-radius: 4px;
}}
QComboBox QAbstractItemView::item {{
    padding: 5px 8px;
    color: {p.primary_text};
}}
QComboBox QAbstractItemView::item:hover {{
    background-color: {hover_nav};
}}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    background-color: {p.secondary_bg};
    border-left: 1px solid {p.border};
    width: 18px;
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
    background-color: {sec_btn_hover};
}}
QStatusBar {{
    background-color: {p.sidebar_bg};
    border-top: 1px solid {p.border};
    color: {p.secondary_text};
}}
QLabel#PageTitle {{
    font-size: 20px;
    font-weight: 700;
    color: {p.primary_text};
}}
QLabel#PageSubtitle {{
    font-size: 12px;
    color: {p.secondary_text};
}}
QLabel#StatusSuccess {{
    color: {p.success};
    font-weight: 600;
}}
QLabel#StatusWarning {{
    color: {p.warning};
    font-weight: 600;
}}
QLabel#StatusError {{
    color: {p.error};
    font-weight: 600;
}}
"""


LIGHT_GREEN_STYLESHEET = _build_stylesheet(LIGHT_GREEN_PALETTE, is_light=True)
DARK_STYLESHEET = _build_stylesheet(DARK_PALETTE, is_light=False)


def normalize_theme_name(theme: str) -> str:
    lowered = (theme or "light_green").strip().lower()
    if lowered in {"light", "light_green", "green"}:
        return "light_green"
    if lowered == "dark":
        return "dark"
    return "light_green"


def get_palette(theme: str = "light_green") -> ThemePalette:
    if normalize_theme_name(theme) == "dark":
        return DARK_PALETTE
    return LIGHT_GREEN_PALETTE


def get_stylesheet(theme: str = "light_green") -> str:
    if normalize_theme_name(theme) == "dark":
        return DARK_STYLESHEET
    return LIGHT_GREEN_STYLESHEET


def install_tooltip_style(app) -> None:
    """Configure short hover wake-up delay for responsive PySide6 tooltips."""
    from PySide6.QtWidgets import QProxyStyle, QStyle

    if app is None or getattr(app, "_hw_tooltip_style_installed", False):
        return

    class _TooltipProxyStyle(QProxyStyle):
        def styleHint(self, hint, option=None, widget=None, returnData=None):  # type: ignore[override]
            if hint == QStyle.StyleHint.SH_ToolTip_WakeUpDelay:
                return 200
            if hint == QStyle.StyleHint.SH_ToolTip_FallAsleepDelay:
                return 100
            return super().styleHint(hint, option, widget, returnData)

    app.setStyle(_TooltipProxyStyle(app.style()))
    app._hw_tooltip_style_installed = True
