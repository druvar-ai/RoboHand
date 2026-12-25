"""Application entrypoint for HandWrite Studio."""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path


def _write_startup_error(exc: BaseException) -> None:
    """Persist fatal startup tracebacks next to executable/root for diagnostics."""
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    err_file = base / "startup_error.log"
    err_file.write_text(
        f"Fatal startup error: {exc}\n\n{traceback.format_exc()}",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    try:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--smoke-test", action="store_true")
        args, qt_args = parser.parse_known_args(argv if argv is not None else sys.argv[1:])

        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from app.container import ServiceContainer
        from ui.windows.main_window import MainWindow

        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication([sys.argv[0], *qt_args])
        app.setApplicationName("HandWrite Studio")
        app.setOrganizationName("HandWriteStudio")

        container = ServiceContainer()
        window = MainWindow(container)
        window.show()

        if args.smoke_test:
            # Navigate all pages briefly to verify UI & bundled resources in standalone mode
            window._allow_close_prompt = False
            for key in window._page_keys:
                window.navigate_to(key)
            app.processEvents()
            window.close()
            return 0

        return app.exec()
    except BaseException as exc:
        _write_startup_error(exc)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
