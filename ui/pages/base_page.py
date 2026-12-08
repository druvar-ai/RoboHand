"""Base class for all 14 HandWrite Studio application pages."""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QThreadPool, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QVBoxLayout, QWidget

from app.container import ServiceContainer
from ui.workers import BackgroundWorker


class BasePage(QWidget):
    """Shared page base class providing header construction, navigation, and background task execution."""

    navigate_requested = Signal(str)
    status_message = Signal(str)
    busy_changed = Signal(bool, str)
    state_changed = Signal()

    page_key: str = "base"
    page_title: str = "Page"
    page_subtitle: str = ""

    def __init__(self, container: ServiceContainer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.container = container
        self._active_workers: list[BackgroundWorker] = []

        self.root_layout = QVBoxLayout(self)
        self.root_layout.setContentsMargins(20, 16, 20, 16)
        self.root_layout.setSpacing(12)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self._title_label = QLabel(self.page_title)
        self._title_label.setObjectName("PageTitle")
        self._subtitle_label = QLabel(self.page_subtitle)
        self._subtitle_label.setObjectName("PageSubtitle")
        self._subtitle_label.setWordWrap(True)
        title_box.addWidget(self._title_label)
        title_box.addWidget(self._subtitle_label)
        header.addLayout(title_box, 1)
        self.header_actions = QHBoxLayout()
        header.addLayout(self.header_actions)
        self.root_layout.addLayout(header)

    def on_activated(self) -> None:
        """Called when the user navigates to this page."""

    def run_background(
        self,
        fn: Callable[..., Any],
        *,
        busy_message: str = "Processing...",
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        worker = BackgroundWorker(fn)
        self._active_workers.append(worker)
        self.busy_changed.emit(True, busy_message)

        def _handle_result(res: Any) -> None:
            if on_success:
                on_success(res)

        def _handle_error(err: str) -> None:
            if on_error:
                on_error(err)
            else:
                QMessageBox.critical(self, "Operation Failed", err)

        def _cleanup() -> None:
            if worker in self._active_workers:
                self._active_workers.remove(worker)
            self.busy_changed.emit(False, "Ready")

        worker.signals.result.connect(_handle_result)
        worker.signals.error.connect(_handle_error)
        worker.signals.finished.connect(_cleanup)
        QThreadPool.globalInstance().start(worker)
