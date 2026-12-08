# Anycubic Kobra 2 Neo Pen-Plotting Calibration Guide

> **Safety Warning:** Never start a physical plot without verifying pen-mount clearance, paper clamps, and Z heights. The default machine profile is uncalibrated (`is_calibrated = false`) until you complete physical checks.

## Prerequisites

1. A rigid, compliant (spring-loaded) pen holder mounted securely to the printhead carriage.
2. A flat sheet of paper (default template: `148 x 195 mm`, fitting comfortably inside the `220 x 220 mm` bed) taped or clipped flat outside the usable writing bounds.
3. A FAT32-formatted MicroSD card for transferring calibration and job `.gcode` files.

## Step-by-Step Calibration

1. **Measure Pen Mount Offsets (`pen_offset_x_mm`, `pen_offset_y_mm`)**:
   - Measure the horizontal offset from the printer's nozzle center to your mounted pen tip.
   - Enter these values on the **Printer Configuration** page.
2. **Home Axes (Step 1 in Calibration Page)**:
   - Confirm the pen tip sits **above** the inductive bed probe / nozzle so homing Z does not crash the pen into the bed, or remove the pen during initial homing.
   - Export and run **1. Home Axes** from MicroSD.
3. **Verify XY Paper Origin (Step 2)**:
   - Run **2. Determine / Check XY Origin** (`M0` pause). Check whether the pen tip sits above the paper's front-left corner (`origin_x_mm`, `origin_y_mm`). Adjust until aligned.
4. **Dry-Run Paper Perimeter (Step 3)**:
   - Run **3. Test XY Movement** at `z_pen_up_mm` to confirm the pen clears all tape/clips at all four corners.
5. **Calibrate Z Pen-Up and Z Pen-Down (Steps 4–7)**:
   - Use **4. Determine Z Pen-Up Position** to verify the pen clears the paper by `3–6 mm` without dragging.
   - Lower `z_pen_down_mm` gradually in `0.2 mm` increments using **5/6. Test Paper Contact** until the pen touches paper cleanly with gentle spring compression.
   - Account for `paper_thickness_mm` (default `0.10 mm` for standard 80 gsm paper).
6. **Run Full Calibration Pattern (Steps 8–9)**:
   - Export **9. Generate Full Calibration Pattern** and run on scrap paper.
   - Inspect corner squareness, diagonal pen-up transitions (zero drag marks), line consistency, and writing speed.
7. **Save & Mark Calibrated**:
   - Enter your verified measurements in **Calibration → Record Verified Calibration Measurements**, check *"I physically verified these measurements on the printer"*, and click **Save Calibration Record & Apply**.

## Plotting Diagrams + Handwriting

- Diagrams use the **exact same calibrated XY bed bounds and Z pen-up/pen-down heights** as handwritten text via the unified `DrawingDocument` pipeline.
- Every discontinuous box, connector, arrowhead, and handwritten label executes an explicit `G0 Z{z_pen_up}` lift before rapid travel and `G1 Z{z_pen_down}` before drawing.
- Before plotting pages containing dense diagrams, check **G-Code Simulator** for pen-lift count, estimated duration, and out-of-bounds alerts, and ensure your pen tip does not bleed/smudge on repeated corner overlaps.

## Important Firmware Notes

- HandWrite Studio **never** emits `M851` (Z-offset override) or `M500` (EEPROM save), so your existing 3D printing Z-offset remains untouched.
- Heating (`M104`/`M109`/`M140`/`M190`) and filament extrusion (`E` axis) are disabled and blocked by the G-code validator.
