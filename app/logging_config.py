"""Structured rotating logging setup and in-memory log buffer for diagnostics."""

from __future__ import annotations

import logging
from collections import deque
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Lock
from typing import Callable


class InMemoryLogBuffer(logging.Handler):
    """Thread-safe ring buffer handler so the UI diagnostics view can inspect live logs."""

    def __init__(self, maxlen: int = 1000) -> None:
        super().__init__()
        self._records: deque[str] = deque(maxlen=maxlen)
        self._lock = Lock()
        self._listeners: list[Callable[[str], None]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            with self._lock:
                self._records.append(msg)
                listeners = list(self._listeners)
            for callback in listeners:
                try:
                    callback(msg)
                except Exception:
                    pass
        except Exception:
            self.handleError(record)

    def get_lines(self, limit: int = 500) -> list[str]:
        with self._lock:
            items = list(self._records)
        return items[-limit:]

    def add_listener(self, callback: Callable[[str], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[str], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)


_MEMORY_HANDLER = InMemoryLogBuffer(maxlen=2000)


class UTCFormatter(logging.Formatter):
    """Formatter using ISO-8601 UTC timestamps for structured diagnostic logs."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def get_memory_log_handler() -> InMemoryLogBuffer:
    return _MEMORY_HANDLER


def configure_logging(logs_dir: Path, level: str = "INFO") -> Path:
    """Configure root logger with rotating file output, console stream, and memory buffer."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "handwrite_studio.log"

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(numeric_level)

    # Avoid duplicating handlers if called repeatedly (e.g., in tests)
    for existing in list(root.handlers):
        root.removeHandler(existing)
        if isinstance(existing, RotatingFileHandler):
            existing.close()

    fmt = UTCFormatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(fmt)

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(numeric_level)
    stream_handler.setFormatter(fmt)

    _MEMORY_HANDLER.setLevel(numeric_level)
    _MEMORY_HANDLER.setFormatter(fmt)

    root.addHandler(file_handler)
    root.addHandler(stream_handler)
    root.addHandler(_MEMORY_HANDLER)

    logging.getLogger("PIL").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger(__name__).info("Logging configured at %s (file=%s)", level, log_file)
    return log_file
