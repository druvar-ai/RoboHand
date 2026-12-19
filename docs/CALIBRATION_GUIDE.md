# Anycubic Kobra 2 Neo One-Time Setup & Verification Guide

> **Safety Warning:** Nominal offset values (`+65.0, 0.0, -10.0 mm`) and pause command defaults are initial hardware reference estimates ONLY. Complete this one-time hardware verification on a blank sheet before running unattended jobs, and **do NOT claim physical M0/M25 or offset compatibility without testing on the actual printer**. During normal operation, users only enter document content, book thickness (mm), and page orientation.

## 1. Persistent Hardware Profile (`Hardware: Printer Profile`)

Configure once and reuse across all documents:
- **Printer Model:** Anycubic Kobra 2 Neo (`220 × 220 × 250 mm` bed, Marlin firmware)
- **Pen Mounting Geometry (`pen_tip_relative_to_nozzle`):**
  - **Offset X (`+65.0 mm` nominal):** Pen tip mounted ~65 mm right of nozzle tip.
  - **Offset Y (`0.0 mm` nominal):** Aligned along Y with nozzle tip.
  - **Offset Z (`-10.0 mm` nominal, configurable):** Pen tip extends ~10 mm **below** nozzle tip so `carriage_z = target_pen_z - pen_offset_z_mm` keeps the nozzle clear of paper/book surfaces.
- **Lift, Pressure & Speeds:**
  - `pen_lift_height_mm` (default `5.0 mm`), `safe_travel_lift_mm` (default `12.0 mm`), `writing_pressure_offset_mm` (`0.0 mm` default), printable X/Y bounds (`10..210 mm`), writing speed (`1500 mm/min`), travel speed (`3600 mm/min`).
- **Firmware Pause Command:** `SEPARATE_FILES` (safest default until `M25` or `M0` is tested on the printer).

## 2. One-Time Verification Procedure (Not Repeated Per Book)

1. Open **Hardware: Printer Profile** and confirm bed limits, mounting XY offsets, lift height, and pause mode.
2. Open **Hardware: Offset & Pause Verify** on a blank sheet (book thickness `0 mm`):
   - **Measure actual pen-to-nozzle Z offset**: do not assume `-10.0 mm` is exact; verify slow `Low-Force Test Pen Contact` (`pen_contact_jog`) and adjust `Nozzle-to-Pen Z Offset` until pen touches paper lightly while nozzle keeps clear (`>= 2.5 mm` minimum, `>= 10 mm` nominal).
   - **Dry-Run XY Alignment**: run `Move Pen Above Paper Origin` and `Dry-Run Paper Perimeter`.
   - **Verify Firmware Pause / Resume**: run `Test Firmware Pause / Resume Alignment (M25 / M0)`. Confirm the printer lifts cleanly, parks, pauses cleanly on `M25` or `M0`, displays `M117`, and resumes aligned without XY/Z drift. Do **not** assume `M0` works on Kobra 2 Neo stock firmware without running this check.
   - Check verification and click **Validate & Save Manual Calibration**.

## 3. Normal Workflow (No Calibration Required)

After one-time setup, enter/import document content, enter **Book / Page Thickness (mm)** (plus optional per-page turn delta), choose **Portrait** or **Landscape**, generate and approve the **Handwriting Preview**, and export G-code. Z heights (`pen_down_z`, `pen_up_z`, `safe_travel_z`) are automatically calculated per page from your persistent profile + book thickness.

## 4. Heating & Firmware Protections

- HandWrite Studio emits **no** heating commands (`M104`, `M109`, `M140`, `M190`), **no** extrusion (`E`), **no** auto-leveling (`G29`), and **no** EEPROM writes (`M500`, `M851`).
