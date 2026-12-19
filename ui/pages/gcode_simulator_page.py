"""Page 11: G-Code Simulator — visual preview of exact validated G-code trajectories."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
)

from app.container import ServiceContainer
from core.simulation.simulator import GCodeSimulator, SimulationResult
from ui.pages.base_page import BasePage
from ui.widgets.gcode_canvas_widget import GCodeCanvasWidget


class GCodeSimulatorPage(BasePage):
    page_key = "gcode_simulator"
    page_title = "G-Code Simulator"
    page_subtitle = (
        "Visual simulation of exact exported G-code: paper bounds, margins, pen-down strokes, "
        "pen-up travel, and out-of-bounds alerts"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        export_btn = QPushButton("Send to Print Job Manager →")
        export_btn.clicked.connect(lambda: self.navigate_requested.emit("print_jobs"))
        self.header_actions.addWidget(export_btn)

        bar = QHBoxLayout()
        self.stats_label = QLabel("No G-code simulated.")
        self.stats_label.setWordWrap(True)

        self.cb_pen_up = QCheckBox("Show Pen-Up Travel (Orange)")
        self.cb_pen_up.setChecked(True)
        self.cb_pen_up.toggled.connect(lambda v: self.canvas.set_show_pen_up(v))

        self.page_spin = QSpinBox()
        self.page_spin.setPrefix("Page ")
        self.page_spin.setMinimum(1)
        self.page_spin.valueChanged.connect(self._on_page_changed)

        self.pass_combo = QComboBox()
        self.pass_combo.addItem("All Passes", None)
        self.pass_combo.currentIndexChanged.connect(self._on_pass_changed)

        z_in = QPushButton("Zoom +")
        z_in.setProperty("secondary", True)
        z_in.clicked.connect(lambda: self.canvas.zoom_in())
        z_out = QPushButton("Zoom -")
        z_out.setProperty("secondary", True)
        z_out.clicked.connect(lambda: self.canvas.zoom_out())
        z_rst = QPushButton("Reset")
        z_rst.setProperty("secondary", True)
        z_rst.clicked.connect(lambda: self.canvas.reset_view())

        bar.addWidget(self.stats_label, 1)
        bar.addWidget(self.cb_pen_up)
        bar.addWidget(self.page_spin)
        bar.addWidget(self.pass_combo)
        bar.addWidget(z_in)
        bar.addWidget(z_out)
        bar.addWidget(z_rst)
        self.root_layout.addLayout(bar)

        self.canvas = GCodeCanvasWidget()
        self.canvas.set_theme_name(container.config.theme)
        self.root_layout.addWidget(self.canvas, 1)
        self._simulator = GCodeSimulator(validator=container.gcode_validator)

    def set_theme_name(self, theme_name: str) -> None:
        self.canvas.set_theme_name(theme_name)

    def on_activated(self) -> None:
        st = self.container.active_state
        if st.generated_gcode is None or st.active_machine is None:
            self.canvas.set_simulation(None, None)
            self.stats_label.setText("Generate G-code first to preview exact machine simulation.")
            return

        gcode_text = st.generated_gcode.combined_gcode
        machine = st.active_machine

        def _work() -> SimulationResult:
            return self._simulator.simulate(gcode_text, machine)

        def _done(sim: SimulationResult) -> None:
            self.page_spin.blockSignals(True)
            self.page_spin.setMaximum(max(1, sim.page_count))
            self.page_spin.setValue(1)
            self.page_spin.blockSignals(False)

            self.pass_combo.blockSignals(True)
            self.pass_combo.clear()
            self.pass_combo.addItem("All Passes", None)
            for p_idx in range(sim.pass_count):
                self.pass_combo.addItem(f"Pass {p_idx + 1}", p_idx)
            self.pass_combo.blockSignals(False)

            pc = st.page_config
            pw, ph = pc.effective_dimensions()
            self.canvas.set_simulation(
                sim,
                machine,
                page_index=0,
                pass_filter=None,
                page_width_mm=pw,
                page_height_mm=ph,
                orientation=pc.orientation,
                page_number_text=f"Page 1 of {max(1, sim.page_count)}",
            )
            oob_text = (
                f" | ⚠ OOB SEGMENTS: {sim.out_of_bounds_count}"
                if sim.out_of_bounds_count > 0
                else " | Bounds: OK"
            )
            pause_txt = f" | Passes: {sim.pass_count} | Reposition Pauses: {len(sim.pause_events)}" if sim.pass_count > 1 or sim.pause_events else ""
            self.stats_label.setText(
                f"Pages: {sim.page_count}{pause_txt} | Write Length: {sim.writing_length_mm:.1f} mm | "
                f"Travel: {sim.travel_length_mm:.1f} mm | Pen Lifts: {sim.pen_lifts} | "
                f"Estimated Duration: {sim.estimated_duration_s:.1f} s [ESTIMATE]{oob_text}"
            )

        self.run_background(_work, busy_message="Simulating G-code trajectories...", on_success=_done)

    def _on_page_changed(self, page_num: int) -> None:
        st = self.container.active_state
        pc = st.page_config
        pw, ph = pc.effective_dimensions()
        idx = max(0, page_num - 1)
        total = max(1, self.page_spin.maximum())
        self.canvas.set_page_geometry(
            width_mm=pw,
            height_mm=ph,
            orientation=pc.orientation,
            page_number_text=f"Page {idx + 1} of {total}",
        )
        self.canvas.set_page_index(idx)

    def _on_pass_changed(self) -> None:
        self.canvas.set_pass_filter(self.pass_combo.currentData())
