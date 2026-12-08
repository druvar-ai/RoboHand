"""Interactive Multi-Pass Repositioning Checkpoint dialog (never auto-resumes)."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from core.printer.multipass import RepositionCheckpoint


class RepositionCheckpointDialog(QDialog):
    """Pauses multi-pass execution cleanly with settling timer and explicit user confirmation."""

    ACTION_RESUME = 1
    ACTION_PREVIEW_NEXT = 2
    ACTION_RECHECK = 3
    ACTION_ABORT = 0

    def __init__(
        self,
        checkpoint: RepositionCheckpoint,
        *,
        preview_next_callback=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.checkpoint = checkpoint
        self.chosen_action = self.ACTION_ABORT
        self._preview_cb = preview_next_callback
        self._remaining_s = float(checkpoint.settling_delay_s)

        self.setWindowTitle(
            f"Pass {checkpoint.after_pass_number} Complete — Notebook Repositioning Checkpoint"
        )
        self.setMinimumWidth(520)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        title = QLabel(checkpoint.title)
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #203328;")
        lay.addWidget(title)

        meta = QLabel(
            f"After Pass {checkpoint.after_pass_number} → Preparing Pass {checkpoint.before_pass_number}  |  "
            f"Recommended upward notebook shift: {checkpoint.recommended_shift_y_mm:.1f} mm  |  "
            f"Alignment Mark Y: {checkpoint.registration_mark_y_mm:.1f} mm"
        )
        meta.setWordWrap(True)
        lay.addWidget(meta)

        steps_lbl = QLabel("\n".join(checkpoint.instructions))
        steps_lbl.setWordWrap(True)
        steps_lbl.setStyleSheet("padding: 8px; border: 1px solid #C7DDC8; background: #FFFFFF; border-radius: 6px;")
        lay.addWidget(steps_lbl)

        self.settling_lbl = QLabel("")
        self.settling_lbl.setWordWrap(True)
        lay.addWidget(self.settling_lbl)

        btn_row = QHBoxLayout()
        self.btn_abort = QPushButton("Abort")
        self.btn_abort.setProperty("danger", True)
        self.btn_abort.clicked.connect(self._on_abort)

        self.btn_recheck = QPushButton("Recheck Alignment")
        self.btn_recheck.setProperty("secondary", True)
        self.btn_recheck.clicked.connect(self._on_recheck)

        self.btn_preview_next = QPushButton("Preview Next Pass")
        self.btn_preview_next.setProperty("secondary", True)
        self.btn_preview_next.clicked.connect(self._on_preview_next)

        self.btn_resume = QPushButton("Resume Next Pass →")
        self.btn_resume.clicked.connect(self._on_resume)

        btn_row.addWidget(self.btn_abort)
        btn_row.addWidget(self.btn_recheck)
        btn_row.addWidget(self.btn_preview_next)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_resume)
        lay.addLayout(btn_row)

        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._on_tick)

        if self._remaining_s > 0.05:
            self.btn_resume.setEnabled(False)
            self._update_settling_text()
            self._timer.start()
        else:
            self._on_settling_complete()

    def _update_settling_text(self) -> None:
        self.settling_lbl.setText(
            f"Initial settling delay active ({self._remaining_s:.1f} s remaining). "
            "Resume will remain paused until you confirm manually."
        )

    def _on_tick(self) -> None:
        self._remaining_s = max(0.0, self._remaining_s - 0.2)
        if self._remaining_s <= 0.0:
            self._timer.stop()
            self._on_settling_complete()
        else:
            self._update_settling_text()

    def _on_settling_complete(self) -> None:
        self.btn_resume.setEnabled(True)
        self.settling_lbl.setText(
            "Settling delay complete. Printer remains safely paused — press 'Resume Next Pass →' only after confirming alignment."
        )

    def _on_resume(self) -> None:
        self.chosen_action = self.ACTION_RESUME
        self.accept()

    def _on_preview_next(self) -> None:
        self.chosen_action = self.ACTION_PREVIEW_NEXT
        if self._preview_cb is not None:
            self._preview_cb(self.checkpoint.before_pass_number - 1)
        else:
            self.accept()

    def _on_recheck(self) -> None:
        self.chosen_action = self.ACTION_RECHECK
        self.settling_lbl.setText(
            f"Alignment Recheck: Verify bottom notebook edge aligns with plate edge "
            f"(shift={self.checkpoint.recommended_shift_y_mm:.1f} mm, mark Y={self.checkpoint.registration_mark_y_mm:.1f} mm)."
        )

    def _on_abort(self) -> None:
        self.chosen_action = self.ACTION_ABORT
        self.reject()
