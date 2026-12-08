"""Background task runner using QThreadPool so heavy CV/ML/G-code work never freezes UI."""

from __future__ import annotations

import logging
import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

logger = logging.getLogger(__name__)


class WorkerSignals(QObject):
    """Qt signals emitted by BackgroundWorker."""

    progress = Signal(int, str)
    result = Signal(object)
    error = Signal(str)
    finished = Signal()


class BackgroundWorker(QRunnable):
    """Executes a callable in QThreadPool and forwards result/error/progress to UI thread."""

    def __init__(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()

    @Slot()
    def run(self) -> None:
        try:
            res = self.fn(*self.args, **self.kwargs)
            self.signals.result.emit(res)
        except Exception as exc:
            logger.exception("Background task failed: %s", exc)
            self.signals.error.emit(f"{exc}\n\n{traceback.format_exc(limit=3)}")
        finally:
            self.signals.finished.emit()
