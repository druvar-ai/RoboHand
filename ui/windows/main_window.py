"""Main application window with 16-page sidebar & history navigation, project menus, and status bar."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.container import ServiceContainer
from ui.dialogs.project_dialog import NewProjectDialog, OpenProjectDialog
from ui.navigation import NavigationManager
from ui.pages.base_page import BasePage
from ui.pages.calibration_page import CalibrationPage
from ui.pages.dashboard_page import DashboardPage
from ui.pages.diagram_editor_page import DiagramEditorPage
from ui.pages.diagram_library_page import DiagramLibraryPage
from ui.pages.document_import_page import DocumentImportPage
from ui.pages.gcode_generator_page import GCodeGeneratorPage
from ui.pages.gcode_simulator_page import GCodeSimulatorPage
from ui.pages.handwriting_preview_page import HandwritingPreviewPage
from ui.pages.handwritten_extraction_page import HandwrittenExtractionPage
from ui.pages.logs_diagnostics_page import LogsDiagnosticsPage
from ui.pages.page_configuration_page import PageConfigurationPage
from ui.pages.print_job_manager_page import PrintJobManagerPage
from ui.pages.printer_config_page import PrinterConfigPage
from ui.pages.profile_manager_page import ProfileManagerPage
from ui.pages.red_ink_removal_page import RedInkRemovalPage
from ui.pages.sample_analysis_page import SampleAnalysisPage
from ui.pages.settings_page import SettingsPage
from ui.pages.text_editor_page import TextEditorPage
from ui.theme import get_stylesheet, install_tooltip_style, normalize_theme_name


class MainWindow(QMainWindow):
    """Primary desktop window hosting all HandWrite Studio workflow and utility pages."""

    def __init__(self, container: ServiceContainer) -> None:
        super().__init__()
        self.container = container
        self.nav_manager = NavigationManager("dashboard")
        self._allow_close_prompt = True
        self.setWindowTitle(f"{container.config.app_name} v{container.config.app_version}")
        self._build_menu()
        self._build_layout()
        self._build_shortcuts()
        self._build_statusbar()
        self.apply_theme(container.config.theme)
        self._fit_initial_geometry()
        self.navigate_to("dashboard", record_history=False)

    def _fit_initial_geometry(self) -> None:
        """Fit initial window size cleanly within the active monitor's available geometry."""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            target_w = min(1400, max(800, int(avail.width() * 0.94)))
            target_h = min(880, max(540, int(avail.height() * 0.92)))
            self.setMinimumSize(min(920, avail.width()), min(580, avail.height()))
            self.resize(target_w, target_h)
            x = avail.x() + max(0, (avail.width() - target_w) // 2)
            y = avail.y() + max(0, (avail.height() - target_h) // 2)
            self.move(x, y)
        else:
            self.setMinimumSize(920, 580)
            self.resize(1280, 760)

    def toggle_fullscreen(self) -> None:
        """Toggle fullscreen while preserving clean return to previous window state."""
        if self.isFullScreen():
            self.showNormal()
            self._fit_initial_geometry()
        else:
            self.showFullScreen()

    def toggle_maximize(self) -> None:
        """Toggle maximized state strictly within the OS available monitor geometry."""
        if self.isMaximized() or self.isFullScreen():
            self.showNormal()
        else:
            self.showMaximized()

    def _build_menu(self) -> None:
        menubar = self.menuBar()
        file_menu = menubar.addMenu("&File")

        new_act = QAction("&New Project...", self)
        new_act.setShortcut("Ctrl+N")
        new_act.triggered.connect(self._new_project)

        open_act = QAction("&Open Project...", self)
        open_act.setShortcut("Ctrl+O")
        open_act.triggered.connect(self._open_project)

        save_act = QAction("&Save Project", self)
        save_act.setShortcut("Ctrl+S")
        save_act.triggered.connect(self._save_project)

        exit_act = QAction("E&xit", self)
        exit_act.triggered.connect(self.close)

        file_menu.addAction(new_act)
        file_menu.addAction(open_act)
        file_menu.addAction(save_act)
        rec_act = QAction("&Recover Autosaved Snapshot...", self)
        rec_act.triggered.connect(self._recover_autosave_snapshot)
        file_menu.addAction(rec_act)
        file_menu.addSeparator()
        file_menu.addAction(exit_act)

        view_menu = menubar.addMenu("&View")
        toggle_theme = QAction("Toggle Light Green / Dark Theme", self)
        toggle_theme.triggered.connect(self._toggle_theme)
        view_menu.addAction(toggle_theme)
        view_menu.addSeparator()
        max_act = QAction("Maximize / Restore", self)
        max_act.triggered.connect(self.toggle_maximize)
        view_menu.addAction(max_act)
        fs_act = QAction("Toggle Fullscreen", self)
        fs_act.setShortcut("F11")
        fs_act.triggered.connect(self.toggle_fullscreen)
        view_menu.addAction(fs_act)

    def _build_layout(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Sidebar
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setMinimumWidth(200)
        sidebar.setMaximumWidth(250)
        sb_lay = QVBoxLayout(sidebar)
        sb_lay.setContentsMargins(0, 0, 0, 0)
        sb_lay.setSpacing(2)

        title = QLabel("HandWrite Studio")
        title.setObjectName("SidebarTitle")
        subtitle = QLabel("Anycubic Kobra 2 Neo Plotter")
        subtitle.setObjectName("SidebarSubtitle")
        sb_lay.addWidget(title)
        sb_lay.addWidget(subtitle)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("NavList")
        sb_lay.addWidget(self.nav_list, 1)
        root.addWidget(sidebar)

        # Right content area: persistent top-left navigation toolbar + page stack
        content_wrap = QWidget()
        content_lay = QVBoxLayout(content_wrap)
        content_lay.setContentsMargins(0, 0, 0, 0)
        content_lay.setSpacing(0)

        nav_bar = QFrame()
        nav_bar.setObjectName("NavToolbar")
        nav_lay = QHBoxLayout(nav_bar)
        nav_lay.setContentsMargins(12, 6, 12, 6)
        nav_lay.setSpacing(8)

        self.btn_back = QPushButton("← Back")
        self.btn_back.setProperty("secondary", True)
        self.btn_back.setToolTip("Return to previous workflow page (Alt+Left)")
        self.btn_back.clicked.connect(self.navigate_back)

        self.btn_forward = QPushButton("Forward →")
        self.btn_forward.setProperty("secondary", True)
        self.btn_forward.setToolTip("Go to next visited workflow page (Alt+Right)")
        self.btn_forward.clicked.connect(self.navigate_forward)

        self.btn_home = QPushButton("Home")
        self.btn_home.setProperty("secondary", True)
        self.btn_home.setToolTip("Return to Dashboard")
        self.btn_home.clicked.connect(self.navigate_home)

        self.step_indicator_lbl = QLabel("Step 1 of 14: Dashboard")
        self.step_indicator_lbl.setObjectName("StepIndicator")

        nav_lay.addWidget(self.btn_back)
        nav_lay.addWidget(self.btn_forward)
        nav_lay.addWidget(self.btn_home)
        nav_lay.addSpacing(12)
        nav_lay.addWidget(self.step_indicator_lbl, 1)
        content_lay.addWidget(nav_bar)

        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        content_lay.addWidget(self.stack, 1)
        root.addWidget(content_wrap, 1)

        page_classes: list[type[BasePage]] = [
            DashboardPage,
            DocumentImportPage,
            TextEditorPage,
            PageConfigurationPage,
            HandwritingPreviewPage,
            GCodeGeneratorPage,
            GCodeSimulatorPage,
            PrintJobManagerPage,
            DiagramEditorPage,
            DiagramLibraryPage,
            ProfileManagerPage,
            SampleAnalysisPage,
            RedInkRemovalPage,
            HandwrittenExtractionPage,
            PrinterConfigPage,
            CalibrationPage,
            SettingsPage,
            LogsDiagnosticsPage,
        ]
        self._pages: dict[str, BasePage] = {}
        self._page_keys: list[str] = []

        for cls in page_classes:
            page = cls(self.container, self)
            page.navigate_requested.connect(self.navigate_to)
            page.status_message.connect(self._set_status)
            page.busy_changed.connect(self._set_busy)
            page.state_changed.connect(self._refresh_statusbar_context)
            if isinstance(page, SettingsPage):
                page.theme_changed.connect(self.apply_theme)
            if isinstance(page, HandwritingPreviewPage):
                page.save_project_requested.connect(self._save_project)

            if page.page_key == "printer_config":
                sep_item = QListWidgetItem("── Hardware Setup (Configure Once) ──")
                sep_item.setFlags(Qt.ItemFlag.NoItemFlags)
                sep_item.setData(Qt.ItemDataRole.UserRole, None)
                self.nav_list.addItem(sep_item)

            self._pages[page.page_key] = page
            self._page_keys.append(page.page_key)
            self.stack.addWidget(page)

            item = QListWidgetItem(page.page_title)
            item.setData(Qt.ItemDataRole.UserRole, page.page_key)
            self.nav_list.addItem(item)

        self.nav_list.currentRowChanged.connect(self._on_nav_row_changed)

    def _build_shortcuts(self) -> None:
        self.shortcut_back = QShortcut(QKeySequence("Alt+Left"), self)
        self.shortcut_back.activated.connect(self.navigate_back)
        self.shortcut_forward = QShortcut(QKeySequence("Alt+Right"), self)
        self.shortcut_forward.activated.connect(self.navigate_forward)

    def _build_statusbar(self) -> None:
        sb = self.statusBar()
        self._status_lbl = QLabel("Ready")
        self._context_lbl = QLabel()
        self._progress = QProgressBar()
        self._progress.setFixedWidth(180)
        self._progress.setRange(0, 0)
        self._progress.setVisible(False)
        sb.addWidget(self._status_lbl, 1)
        sb.addPermanentWidget(self._context_lbl)
        sb.addPermanentWidget(self._progress)
        self._refresh_statusbar_context()

    def apply_theme(self, theme: str) -> None:
        norm = normalize_theme_name(theme)
        stylesheet = get_stylesheet(norm)
        app = QApplication.instance()
        if app is not None:
            install_tooltip_style(app)
            app.setStyleSheet(stylesheet)
        self.setStyleSheet(stylesheet)
        for page in self._pages.values():
            if hasattr(page, "set_theme_name"):
                page.set_theme_name(norm)

    def _toggle_theme(self) -> None:
        cur = normalize_theme_name(self.container.config.theme)
        new_theme = "dark" if cur == "light_green" else "light_green"
        self.container.config.theme = new_theme  # type: ignore[assignment]
        self.container.config.save()
        self.apply_theme(new_theme)

    def _update_nav_toolbar(self, page_key: str) -> None:
        self.btn_back.setEnabled(self.nav_manager.can_back)
        self.btn_forward.setEnabled(self.nav_manager.can_forward)
        self.btn_home.setEnabled(page_key != "dashboard")
        self.step_indicator_lbl.setText(self.nav_manager.step_indicator_text(page_key))

    def navigate_to(self, page_key: str, *, record_history: bool = True) -> None:
        if page_key not in self._pages:
            return
        # Preserve window state & geometry across page switches so content never resizes MainWindow
        was_maximized = self.isMaximized()
        was_fullscreen = self.isFullScreen()
        saved_geom = self.geometry()

        if record_history:
            self.nav_manager.push(page_key)
        idx = self._page_keys.index(page_key)
        self.nav_list.blockSignals(True)
        for row in range(self.nav_list.count()):
            it = self.nav_list.item(row)
            if it is not None and it.data(Qt.ItemDataRole.UserRole) == page_key:
                self.nav_list.setCurrentRow(row)
                break
        self.nav_list.blockSignals(False)
        self.stack.setCurrentIndex(idx)
        self._pages[page_key].on_activated()
        self._update_nav_toolbar(page_key)
        self._refresh_statusbar_context()

        if was_fullscreen and not self.isFullScreen():
            self.showFullScreen()
        elif was_maximized and not self.isMaximized():
            self.showMaximized()
        elif not was_maximized and not was_fullscreen and self.geometry() != saved_geom:
            self.setGeometry(saved_geom)

    def navigate_back(self) -> None:
        target = self.nav_manager.back()
        if target is not None:
            self.navigate_to(target, record_history=False)

    def navigate_forward(self) -> None:
        target = self.nav_manager.forward()
        if target is not None:
            self.navigate_to(target, record_history=False)

    def navigate_home(self) -> None:
        self.navigate_to("dashboard", record_history=True)

    def _on_nav_row_changed(self, row: int) -> None:
        item = self.nav_list.item(row) if row >= 0 else None
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if isinstance(key, str) and key in self._pages:
            self.navigate_to(key, record_history=True)

    def _set_status(self, msg: str) -> None:
        self._status_lbl.setText(msg)

    def _set_busy(self, busy: bool, msg: str) -> None:
        self._progress.setVisible(busy)
        self._status_lbl.setText(msg)

    def _refresh_statusbar_context(self) -> None:
        st = self.container.active_state
        machine_name = st.active_machine.model_name if st.active_machine else "No Printer Profile"
        thick = st.page_config.book_thickness_mm
        orient = st.page_config.orientation.title()
        dev_label = self.container.compute_device.status_label
        self._context_lbl.setText(
            f"Project: {st.name} | Printer: {machine_name} | Book: {thick:.1f} mm ({orient}) | {dev_label}"
        )

    def confirm_discard_unsaved(self, action_label: str = "continue") -> bool:
        """Confirm before discarding unsaved workspace changes; returns True if safe to proceed."""
        st = self.container.active_state
        if not st.dirty:
            return True
        if not self._allow_close_prompt or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            # Allow test harness teardowns without blocking modal dialogs; tests can override _force_unsaved_prompt
            if not getattr(self, "_force_unsaved_prompt", False):
                return True
        resp = QMessageBox.question(
            self,
            "Unsaved Changes",
            f"You have unsaved changes in '{st.name}'. Save before you {action_label}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if resp == QMessageBox.StandardButton.Cancel:
            return False
        if resp == QMessageBox.StandardButton.Yes:
            self._save_project()
            if self.container.active_state.dirty:
                return False
        return True

    def _new_project(self) -> None:
        if not self.confirm_discard_unsaved("create a new project"):
            return
        dlg = NewProjectDialog(self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        name = dlg.project_name()
        if not name:
            QMessageBox.warning(self, "Invalid Name", "Project name cannot be empty.")
            return
        st = self.container.active_state
        new_state = self.container.project_manager.create_project(
            name=name,
            description=dlg.project_description(),
            active_machine=st.active_machine,
            active_machine_id=st.active_machine_id,
        )
        self.container.active_state = new_state
        self._refresh_statusbar_context()
        self._pages[self._page_keys[self.stack.currentIndex()]].on_activated()
        self._set_status(f"Created project '{name}'.")

    def _open_project(self) -> None:
        if not self.confirm_discard_unsaved("open another project"):
            return
        projects = self.container.repo.list_projects()
        if not projects:
            QMessageBox.information(self, "No Saved Projects", "No projects saved yet. Create one first.")
            return
        dlg = OpenProjectDialog(projects, self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        pid = dlg.selected_project_id()
        if pid is None:
            return
        self.container.active_state = self.container.project_manager.open_project(pid)
        self.container.editor_bridge.notify_document_changed()
        self._refresh_statusbar_context()
        self._pages[self._page_keys[self.stack.currentIndex()]].on_activated()
        self._set_status(f"Opened project '{self.container.active_state.name}'.")

    def _save_project(self) -> None:
        st = self.container.active_state
        if st.project_id is None:
            dlg = NewProjectDialog(self)
            if dlg.exec() != dlg.DialogCode.Accepted:
                return
            name = dlg.project_name()
            if not name:
                return
            created = self.container.project_manager.create_project(
                name=name,
                description=dlg.project_description(),
                active_machine=st.active_machine,
                active_machine_id=st.active_machine_id,
            )
            st.project_id = created.project_id
            st.name = created.name
            st.description = created.description
            st.project_dir = created.project_dir

        self.container.project_manager.save_project(st)
        self._refresh_statusbar_context()
        self._set_status(f"Saved project '{st.name}'.")

    def _recover_autosave_snapshot(self) -> None:
        pm = self.container.project_manager
        if not pm.has_recovery_snapshot():
            QMessageBox.information(self, "Crash Recovery", "No autosave recovery snapshot is currently stored.")
            return
        st = self.container.active_state
        rec = pm.recover_autosave(
            default_machine=st.active_machine,
            default_machine_id=st.active_machine_id,
        )
        if rec is not None:
            self.container.active_state = rec
            self.container.editor_bridge.notify_document_changed()
            self._refresh_statusbar_context()
            self._pages[self._page_keys[self.stack.currentIndex()]].on_activated()
            self._set_status("Recovered document from autosave snapshot.")

    def closeEvent(self, event) -> None:
        if not self.confirm_discard_unsaved("exit HandWrite Studio"):
            event.ignore()
            return
        self.container.project_manager.clear_autosave()
        self.container.shutdown()
        super().closeEvent(event)
