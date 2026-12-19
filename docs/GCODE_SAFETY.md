# HandWrite Studio — Pen-Plotter G-Code & Hardware Safety Reference

> **Important Hardware Disclaimer:** Software validation, coordinate bounds checking, and 3D G-code simulation verify kinematic safety formulas in software only. Physical hardware compatibility MUST NOT be claimed until verified with an actual test run on a physical Anycubic Kobra 2 Neo with the mounted pen clamp installed.

## 1. Signed Pen-to-Nozzle Offset Convention

- **Convention (`pen_tip_relative_to_nozzle`):**  
  `offset = (offset_x_mm, offset_y_mm, offset_z_mm)` is defined as the **pen tip position relative to the extruder nozzle tip**.
- **Nominal Hardware Reference (Side-Mounted Pen Clamp on Anycubic Kobra 2 Neo):**
  - `offset_x_mm = +65.0` (pen tip sits 65.0 mm to the right of the nozzle tip)
  - `offset_y_mm = 0.0` (aligned along Y)
  - `offset_z_mm = -10.0` (pen tip extends 10.0 mm below the nozzle tip)
- **Authoritative Coordinate Transform (`core/geometry/transforms.py`):**
  - $\text{nozzle\_carriage} = \text{pen\_target} - \text{offset}$
  - `nozzle_x = target_pen_x - offset_x_mm`
  - `nozzle_y = target_pen_y - offset_y_mm`
  - `nozzle_z = target_pen_z - offset_z_mm`
  - When pen tip touches a `14.0 mm` notebook sitting on a `0.0 mm` reference surface (`target_pen_z = 14.0 mm`), `nozzle_z = 14.0 - (-10.0) = 24.0 mm`, keeping the nozzle tip **10.0 mm above** the paper surface.

## 2. Nozzle Clearance, Heaters & Forbidden Commands

- **Zero Heating Commands:** HandWrite Studio emits **XYZ-only** pen-plotter G-code (`G21`, `G90`, `G0`, `G1`, `G4`, `M0`/`M25`, `M400`, `M117`). It never emits `M104`, `M109`, `M140`, or `M190`; `GCodeValidator` rejects any heating command.
- **Zero Filament Extrusion:** The `E` extruder axis, `G92`, `M82`, and `M83` are strictly forbidden.
- **Zero Automatic Z-Probe / Leveling:** `G29` and `M420` are blocked in native pen-plotter mode so an installed notebook or external pen clamp cannot crash into the inductive probe.
- **Nozzle-to-Paper Clearance:** Manual calibration requires `nozzle_z - paper_surface >= min_nozzle_clearance_mm` (default `10.0 mm`) at pen contact and rejects positive Z offsets where the nozzle would protrude below the pen tip.

## 3. Multi-Pass Boundary Pause & Repositioning Workflow

When notebook height exceeds calibrated Y travel (e.g., Assignment Notebook `185 × 310 mm`), writing splits cleanly at safe inter-element gaps:
1. Pass 1 finishes and lifts the pen to `safe_z_mm` (`G0 Z{safe}`).
2. Carriage parks safely and waits (`M400`), followed by a 2-second boundary settling pause (`G4 P2000`) and user prompt (`M117 Reposition notebook & confirm Resume`).
3. Depending on configuration, either execution pauses via verified `M0`/`M25` or writes separate per-pass `.gcode` files (`SEPARATE_FILES`) so the operator manually shifts the notebook upward before continuing.

## 4. Export Readiness & Safety Validation (`GCodeValidator.validate_export_readiness`)

Before exporting `.gcode`, HandWrite Studio enforces:
1. Finite, valid signed XY/Z pen offset configuration (`pen_offset_z_mm < 0`).
2. One-time hardware verification when checking hardware profile readiness (`require_verified_profile=True`); normal document book-thickness changes adjust Z dynamically via `compute_height_compensation_z()` without requiring recalibration.
3. Valid notebook/sheet width, height, and non-negative book thickness within printer `max_z_mm`.
4. Transformed nozzle-carriage footprint fits within printer travel limits.
5. Pen-down, pen-up, and safe-travel Z heights satisfy nozzle & mount clearance envelopes above the book surface.
6. Every G-code coordinate stays within physical bed `[0..bed_width, 0..bed_depth]` and usable travel bounds.
7. Zero extrusion (`E`), zero heating (`M104`/`M109`/`M140`/`M190`), zero auto-probing (`G29`/`M420`).
8. Page-turn pauses (`SEPARATE_FILES`, `M25`, `M0`) lift to safe Z, park clear, prompt (`M117`), and re-assert `G21`/`G90` + safe Z clearance before resuming.
