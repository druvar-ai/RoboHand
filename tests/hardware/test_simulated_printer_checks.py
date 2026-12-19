"""Simulated machine calibration tests and physical hardware test gates.

IMPORTANT: Simulated machine tests validate coordinate bounds, Z clearance rules,
and G-code output in software. Physical hardware tests remain skipped unless an
actual calibrated Anycubic Kobra 2 Neo is attached and manually verified.
"""

from __future__ import annotations

import os

import pytest

from core.gcode.validator import GCodeValidator
from core.printer.calibration import CalibrationService
from core.printer.machine_profile import MachineProfile
from core.simulation.simulator import GCodeSimulator


@pytest.mark.unit
def test_simulated_calibration_operations_produce_safe_gcode(default_machine: MachineProfile) -> None:
    svc = CalibrationService()
    validator = GCodeValidator()
    sim = GCodeSimulator(validator)

    ops = [
        svc.generate_home_axes(default_machine),
        svc.generate_origin_check(default_machine),
        svc.generate_xy_boundary_test(default_machine),
        svc.generate_z_pen_test(default_machine, test_contact=False),
        svc.generate_z_pen_test(default_machine, test_contact=True),
        svc.generate_calibration_pattern(default_machine),
    ]
    for op in ops:
        report = validator.validate(op.gcode_text, default_machine)
        assert report.is_valid, f"{op.operation_name} failed validation: {report.errors}"
        assert "M500" not in op.gcode_text
        assert "M851" not in op.gcode_text
        assert "M104" not in op.gcode_text
        assert "M140" not in op.gcode_text
        assert "M109" not in op.gcode_text
        assert "M190" not in op.gcode_text
        assert "G29" not in op.gcode_text
        sim_res = sim.simulate(op.gcode_text, default_machine)
        assert sim_res.out_of_bounds_count == 0


@pytest.mark.hardware
@pytest.mark.skipif(
    os.environ.get("HANDWRITE_PHYSICAL_PRINTER_READY") != "1",
    reason="Physical Anycubic Kobra 2 Neo hardware not connected/verified. Do not claim hardware test passed without physical execution.",
)
def test_physical_kobra_2_neo_calibration_execution() -> None:
    """Placeholder gate for physical printer execution checklist."""
    pytest.fail("Physical printer execution must be verified manually with MicroSD G-code on hardware.")
