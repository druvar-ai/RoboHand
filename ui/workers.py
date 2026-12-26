"""Background task runner using QThreadPool so heavy CV/ML/G-code work never freezes UI."""

from __future__ import annotations

import logging
import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

logger = logging.getLogger(__name__)


def safe_emit(signal: Any, *args: Any) -> bool:
    """Emit a Qt signal safely, ignoring deleted C++ signal sources on shutdown/close."""
    try:
        signal.emit(*args)
        return True
    except RuntimeError:
        logger.debug("Dropped background worker signal because receiver/source was deleted.")
        return False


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
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    @Slot()
    def run(self) -> None:
        try:
            if self._cancelled:
                return
            res = self.fn(*self.args, **self.kwargs)
            if not self._cancelled:
                safe_emit(self.signals.result, res)
        except Exception as exc:
            logger.exception("Background task failed: %s", exc)
            safe_emit(self.signals.error, f"{exc}\n\n{traceback.format_exc(limit=3)}")
        finally:
            safe_emit(self.signals.finished)
