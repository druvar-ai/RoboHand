"""Real G-code file comparator, Anycubic Slicer Next compatibility analyzer, and annotated inspection exporter."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from core.gcode.models import GeneratedGCode, ValidationReport
from core.printer.machine_profile import MachineProfile

ExportTarget = Literal["native_plotter", "inspection_preview"]

INSPECTED_COMMANDS = (
    "G21", "G90", "G91", "G28", "G0", "G1", "G92",
    "M82", "M83", "M104", "M140", "M109", "M190",
    "M400", "M117", "G4", "M0", "M25", "M84",
)

MARLIN_FIRMWARE_SUPPORTED = {
    "G0", "G1", "G4", "G21", "G28", "G90", "G91", "G92",
    "M0", "M25", "M82", "M83", "M84", "M104", "M106", "M107",
    "M109", "M117", "M140", "M190", "M201", "M203", "M204", "M205", "M400",
}

_PARAM_NUM_RE = re.compile(r"([A-Z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")


@dataclass
class GCodeFileInspection:
    """Measured structural and command analysis of a G-code file or text."""

    label: str
    byte_count: int
    line_count: int
    encoding_name: str
    line_ending: Literal["LF", "CRLF", "MIXED", "NONE"]
    header_comments: list[str]
    slicer_signature: str
    has_layer_markers: bool
    has_prusaslicer_config_block: bool
    has_tool_or_extruder_moves: bool
    extrusion_move_count: int
    command_counts: dict[str, int]
    coordinate_modes: list[str]
    startup_commands: list[str]
    shutdown_commands: list[str]
    pause_commands_used: list[str]
    nozzle_temps_c: list[float]
    bed_temps_c: list[float]
    min_z_mm: float | None
    max_z_mm: float | None
    unsupported_by_plotter_validator: list[str] = field(default_factory=list)


@dataclass
class GCodeComparisonReport:
    """Side-by-side comparison of pen-plotter G-code vs filament slicer G-code."""

    left: GCodeFileInspection
    right: GCodeFileInspection
    slicer_import_differences: list[str]
    common_commands: list[str]
    only_in_left: list[str]
    only_in_right: list[str]
    summary_text: str


@dataclass
class GCodeCompatibilityReport:
    """Complete compatibility and readiness report across Slicer, Generic Viewer, and Printer Firmware."""

    target_printer: str
    export_type: str
    gcode_dialect: str
    supported_commands: list[str]
    unsupported_commands: list[str]
    heater_state: str
    heaters_verified_off: bool
    pen_nozzle_calibration_state: str
    notebook_thickness_mm: float
    nozzle_clearance_mm: float
    multipass_config: str
    pause_command_compatibility: str
    hardware_execution_ready: bool
    hardware_block_reasons: list[str]
    slicer_preview_compatible: bool
    slicer_preview_note: str
    generic_viewer_compatible: bool
    generic_viewer_note: str
    printer_firmware_compatible: bool
    printer_firmware_note: str

    def format_text(self) -> str:
        lines = [
            f"Target Printer: {self.target_printer}",
            f"Export Type: {self.export_type}",
            f"G-Code Dialect: {self.gcode_dialect}",
            f"Heater State: {self.heater_state}",
            f"Pen & Nozzle Calibration: {self.pen_nozzle_calibration_state}",
            f"Notebook Thickness: {self.notebook_thickness_mm:.2f} mm | Nozzle-to-Paper Clearance: {self.nozzle_clearance_mm:.2f} mm",
            f"Multi-Pass Config: {self.multipass_config}",
            f"Pause Command Compatibility: {self.pause_command_compatibility}",
            f"Supported Commands: {', '.join(self.supported_commands) or 'None'}",
            f"Unsupported / Disallowed Commands: {', '.join(self.unsupported_commands) or 'None'}",
            "",
            "--- Distinct Compatibility Levels ---",
            f"1. Anycubic Slicer Next Preview: {'YES' if self.slicer_preview_compatible else 'NO'} — {self.slicer_preview_note}",
            f"2. Generic G-Code Viewer / Simulator: {'YES' if self.generic_viewer_compatible else 'NO'} — {self.generic_viewer_note}",
            f"3. Anycubic Kobra 2 Neo Firmware Execution: {'READY' if self.printer_firmware_ready_flag() else 'BLOCKED'} — {self.printer_firmware_note}",
        ]
        if self.hardware_block_reasons:
            lines.append("Hardware Block Reasons:")
            for r in self.hardware_block_reasons:
                lines.append(f"  - {r}")
        return "\n".join(lines)

    def printer_firmware_ready_flag(self) -> bool:
        return self.hardware_execution_ready and self.printer_firmware_compatible


def inspect_gcode_bytes(raw: bytes, *, label: str = "gcode") -> GCodeFileInspection:
    """Parse exact raw bytes and command statistics from a G-code file."""
    crlf_count = raw.count(b"\r\n")
    lf_only_count = raw.count(b"\n") - crlf_count
    if crlf_count > 0 and lf_only_count > 0:
        line_ending: Literal["LF", "CRLF", "MIXED", "NONE"] = "MIXED"
    elif crlf_count > 0:
        line_ending = "CRLF"
    elif lf_only_count > 0:
        line_ending = "LF"
    else:
        line_ending = "NONE"

    has_bom = raw.startswith(b"\xef\xbb\xbf")
    encoding_name = "UTF-8-BOM" if has_bom else "UTF-8"
    text = raw.decode("utf-8-sig", errors="replace")
    return inspect_gcode_text(
        text,
        label=label,
        byte_count=len(raw),
        encoding_name=encoding_name,
        line_ending=line_ending,
    )


def inspect_gcode_file(path: str | Path) -> GCodeFileInspection:
    """Read and inspect an on-disk G-code file."""
    p = Path(path)
    return inspect_gcode_bytes(p.read_bytes(), label=p.name)


def inspect_gcode_text(
    text: str,
    *,
    label: str = "inline",
    byte_count: int | None = None,
    encoding_name: str = "UTF-8",
    line_ending: Literal["LF", "CRLF", "MIXED", "NONE"] | None = None,
) -> GCodeFileInspection:
    """Analyze commands, slicer headers, metadata, coordinate modes, temperatures, and Z bounds."""
    if byte_count is None:
        byte_count = len(text.encode("utf-8"))
    if line_ending is None:
        line_ending = "CRLF" if "\r\n" in text else ("LF" if "\n" in text else "NONE")

    lines = text.splitlines()
    cmd_counts: Counter[str] = Counter()
    header_comments: list[str] = []
    slicer_sig = "None / Unknown"
    has_layer_markers = False
    has_prusa_cfg = False
    has_extruder = False
    extrusion_moves = 0
    coord_modes: list[str] = []
    ordered_cmds: list[str] = []
    nozzle_temps: list[float] = []
    bed_temps: list[float] = []
    zs: list[float] = []
    unsupported_plotter: set[str] = set()

    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if idx < 25 and stripped.startswith(";"):
            header_comments.append(stripped)
        if "generated by " in stripped.lower():
            slicer_sig = stripped.lstrip("; ").strip()
        if ";LAYER_CHANGE" in stripped or re.match(r"^;\s*Z\s*:", stripped):
            has_layer_markers = True
        if "prusaslicer_config = begin" in stripped:
            has_prusa_cfg = True
        if stripped.startswith(";TYPE:") or "extrusion" in stripped.lower():
            if "extrusion width" in stripped.lower() or "filament used" in stripped.lower():
                has_extruder = True

        code_part = raw_line.split(";", 1)[0].strip().upper()
        if not code_part:
            continue
        tokens = code_part.split()
        cmd = tokens[0]
        if re.match(r"^[GM]\d+$", cmd):
            cmd = f"{cmd[0]}{int(cmd[1:])}"
        cmd_counts[cmd] += 1
        ordered_cmds.append(cmd)

        if cmd in {"G21", "G20", "G90", "G91", "M82", "M83"} and cmd not in coord_modes:
            coord_modes.append(cmd)
        if cmd in {"M82", "M83", "G92"}:
            has_extruder = True

        params = {m.group(1): float(m.group(2)) for m in _PARAM_NUM_RE.finditer(code_part)}
        if "E" in params:
            has_extruder = True
            if cmd in {"G0", "G1"}:
                extrusion_moves += 1
        if "Z" in params and cmd in {"G0", "G1"}:
            zs.append(params["Z"])
        if cmd in {"M104", "M109"} and "S" in params:
            nozzle_temps.append(params["S"])
        if cmd in {"M140", "M190"} and "S" in params:
            bed_temps.append(params["S"])

        if cmd not in {"G0", "G1", "G4", "G21", "G28", "G90", "M0", "M25", "M84", "M117", "M204", "M400"}:
            unsupported_plotter.add(cmd)

    # Extract startup (up to 15 commands) and shutdown (last 10 commands)
    startup_cmds = ordered_cmds[:15]
    shutdown_cmds = ordered_cmds[-10:] if ordered_cmds else []
    pauses = [c for c in ("M0", "M25", "G4") if cmd_counts.get(c, 0) > 0]

    return GCodeFileInspection(
        label=label,
        byte_count=byte_count,
        line_count=len(lines),
        encoding_name=encoding_name,
        line_ending=line_ending,
        header_comments=header_comments,
        slicer_signature=slicer_sig,
        has_layer_markers=has_layer_markers,
        has_prusaslicer_config_block=has_prusa_cfg,
        has_tool_or_extruder_moves=has_extruder,
        extrusion_move_count=extrusion_moves,
        command_counts=dict(cmd_counts),
        coordinate_modes=coord_modes,
        startup_commands=startup_cmds,
        shutdown_commands=shutdown_cmds,
        pause_commands_used=pauses,
        nozzle_temps_c=nozzle_temps,
        bed_temps_c=bed_temps,
        min_z_mm=min(zs) if zs else None,
        max_z_mm=max(zs) if zs else None,
        unsupported_by_plotter_validator=sorted(unsupported_plotter),
    )


def compare_gcode_files(plotter_path: str | Path, slicer_path: str | Path) -> GCodeComparisonReport:
    """Perform empirical comparison between pen-plotter G-code and filament slicer G-code."""
    left = inspect_gcode_file(plotter_path)
    right = inspect_gcode_file(slicer_path)
    left_cmds = set(left.command_counts.keys())
    right_cmds = set(right.command_counts.keys())

    diffs: list[str] = []
    if not left.has_layer_markers and right.has_layer_markers:
        diffs.append(
            "3D-Print Layer Metadata Missing: Slicer file declares ';LAYER_CHANGE' and ';Z:' markers "
            "needed for Anycubic Slicer Next's layer-by-layer preview parser; pen-plotter file is 2D XY + Z pen-lift."
        )
    if not left.has_prusaslicer_config_block and right.has_prusaslicer_config_block:
        diffs.append(
            "Slicer Config Footer Missing: Slicer file ends with '; prusaslicer_config = begin ... end' and "
            "'; filament used' summary parsed by PrusaSlicer/OrcaSlicer/Anycubic Slicer Next."
        )
    if not left.has_tool_or_extruder_moves and right.has_tool_or_extruder_moves:
        diffs.append(
            f"Extruder Axis (E) Absent: Slicer file contains {right.extrusion_move_count} E-extrusion moves, "
            "G92 E0 resets, and M82/M83 extruder modes; pen-plotter file intentionally omits filament extrusion."
        )
    if right.nozzle_temps_c or right.bed_temps_c:
        diffs.append(
            f"Heating Sequences: Slicer file heats nozzle ({max(right.nozzle_temps_c, default=0)}C) and "
            f"bed ({max(right.bed_temps_c, default=0)}C) using M104/M140/M109/M190; plotter keeps heaters OFF (0C)."
        )
    if left.slicer_signature == "None / Unknown" and right.slicer_signature != "None / Unknown":
        diffs.append(
            f"Generator Header Differs: Slicer file declares '{right.slicer_signature}' on line 1; "
            "plotter file has custom HandWrite Studio comment headers."
        )
    if left.min_z_mm is not None and left.min_z_mm <= 2.0 and "G28" in left.command_counts:
        diffs.append(
            f"Legacy Hardware Collision Risk in {left.label}: starts with bare-bed 'G28' and dips to "
            f"Z={left.min_z_mm:.3f} mm (unsafe for raised ~14 mm notebooks)."
        )

    summary = (
        f"Anycubic Slicer Next opens '{right.label}' because it is PrusaSlicer filament G-code with "
        f";LAYER_CHANGE markers, E-axis extrusion ({right.extrusion_move_count} moves), heating commands, "
        f"and a '; prusaslicer_config' block. It rejects '{left.label}' because Anycubic Slicer Next's "
        "G-code previewer expects 3D filament-printing metadata and E extrusion — NOT because Marlin XYZ "
        "plotting commands (G21/G90/G0/G1/M400/M0/M84) are invalid on Anycubic Kobra 2 Neo firmware."
    )
    return GCodeComparisonReport(
        left=left,
        right=right,
        slicer_import_differences=diffs,
        common_commands=sorted(left_cmds & right_cmds),
        only_in_left=sorted(left_cmds - right_cmds),
        only_in_right=sorted(right_cmds - left_cmds),
        summary_text=summary,
    )


def build_inspection_preview_gcode(
    native_gcode: str,
    machine: MachineProfile,
    *,
    generated: GeneratedGCode | None = None,
) -> str:
    """Wrap Native Pen Plotter G-code with standardized viewer annotations (NO fake extrusion, heaters 0C)."""
    ps = machine.paper_surface
    z_down = machine.effective_z_pen_down()
    z_up = machine.effective_z_pen_up()
    z_thresh = (z_down + z_up) * 0.5

    header = [
        "; === HANDWRITE STUDIO — INSPECTION & PREVIEW EXPORT (NON-FILAMENT ANNOTATION) ===",
        f"; Printer: {machine.model_name} ({machine.name}) | Dialect: {machine.firmware_flavor} Metric Absolute",
        f"; Heater State: NONE (Nozzle={ps.target_nozzle_temp_c}C, Bed={ps.target_bed_temp_c}C ambient; zero heating commands)",
        f"; Notebook Thickness={ps.notebook_thickness_mm:.2f} mm, Plate={ps.plate_thickness_mm:.2f} mm, Spacer={ps.spacer_thickness_mm:.2f} mm",
        f"; Calibrated Surface Z={ps.measured_paper_surface_z_mm:.2f} mm | Z_down={z_down:.3f} mm | Z_up={z_up:.3f} mm | NozzleClr={ps.nozzle_clearance_over_paper_at_pen_down_mm():.2f} mm",
        f"; Pages={generated.page_count if generated else 1} | Passes={generated.pass_count if generated else 1}",
        "; NOTE: This preview omits fake E extrusion and omits slicer filament hacks.",
    ]

    annotated: list[str] = list(header)
    for raw in native_gcode.splitlines():
        code = raw.split(";", 1)[0].strip().upper()
        if code.startswith("G1 ") and "Z" in code and "X" not in code and "Y" not in code:
            m = _PARAM_NUM_RE.search(code.split("Z", 1)[1])
            if m and float(raw.split("Z", 1)[1].split()[0]) <= z_thresh:
                annotated.append(f"{raw} ; [PEN_DOWN CONTACT]")
                continue
        elif code.startswith("G0 ") and "Z" in code and "X" not in code and "Y" not in code:
            annotated.append(f"{raw} ; [PEN_UP CLEARANCE]")
            continue
        elif code.startswith("G0 ") and ("X" in code or "Y" in code):
            annotated.append(f"{raw} ; [TRAVEL]")
            continue
        annotated.append(raw)
    return "\n".join(annotated) + "\n"


def evaluate_gcode_compatibility(
    gcode_text: str,
    machine: MachineProfile | None,
    *,
    export_target: ExportTarget = "native_plotter",
    validation_report: ValidationReport | None = None,
    gcode_outdated: bool = False,
) -> GCodeCompatibilityReport:
    """Evaluate compatibility cleanly across Slicer Preview, Generic Viewer, and Hardware Execution."""
    insp = inspect_gcode_text(gcode_text, label=export_target)
    all_cmds = sorted(insp.command_counts.keys())
    unsupported_fw = sorted([c for c in all_cmds if c not in MARLIN_FIRMWARE_SUPPORTED])

    max_noz_t = max(insp.nozzle_temps_c, default=0.0)
    max_bed_t = max(insp.bed_temps_c, default=0.0)
    has_heat_cmds = any(c in insp.command_counts for c in ("M104", "M109", "M140", "M190"))
    heaters_off = (max_noz_t <= 0.0) and (max_bed_t <= 0.0) and (not has_heat_cmds)
    heater_state = (
        "Nozzle: 0°C, Bed: 0°C — Heaters OFF (zero heating commands emitted)"
        if heaters_off
        else f"UNSAFE HEATING COMMANDS DETECTED: cmds={[c for c in ('M104','M109','M140','M190') if c in insp.command_counts]}, Nozzle={max_noz_t}°C, Bed={max_bed_t}°C"
    )

    block_reasons: list[str] = []
    if not heaters_off:
        block_reasons.append("Heating commands (M104/M109/M140/M190) are forbidden in native pen-plotter output.")
    if validation_report is not None and not validation_report.is_valid:
        block_reasons.append(f"G-code validator failed ({validation_report.error_count} error(s)).")
    if gcode_outdated:
        block_reasons.append("G-code is outdated because document geometry changed.")

    if machine is None:
        block_reasons.append("No active MachineProfile configured.")
        return GCodeCompatibilityReport(
            target_printer="Unconfigured",
            export_type="Native Pen Plotter G-code" if export_target == "native_plotter" else "Inspection & Preview Export",
            gcode_dialect="Marlin 2.x Metric Absolute (G21/G90)",
            supported_commands=[c for c in all_cmds if c in MARLIN_FIRMWARE_SUPPORTED],
            unsupported_commands=unsupported_fw,
            heater_state=heater_state,
            heaters_verified_off=heaters_off,
            pen_nozzle_calibration_state="Not calibrated",
            notebook_thickness_mm=0.0,
            nozzle_clearance_mm=0.0,
            multipass_config="Unknown",
            pause_command_compatibility="Unknown",
            hardware_execution_ready=False,
            hardware_block_reasons=block_reasons,
            slicer_preview_compatible=False,
            slicer_preview_note="Requires 3D-print filament metadata (E-axis / LAYER_CHANGE); intentionally not faked.",
            generic_viewer_compatible=bool(gcode_text.strip()),
            generic_viewer_note="Compatible with HandWrite Studio Simulator & standard XYZ G-code viewers.",
            printer_firmware_compatible=False,
            printer_firmware_note="Blocked: No machine profile.",
        )

    ps = machine.paper_surface
    if not (machine.is_calibrated or machine.vertical_offset_verified or ps.is_calibrated):
        block_reasons.append("One-time pen-to-nozzle vertical offset verification pending in Hardware Setup.")
    elif ps.is_calibrated:
        cal_ok, cal_errs = ps.validate_calibration_state(max_z_mm=machine.max_z_mm, min_z_mm=machine.min_allowed_z_mm)
        if not cal_ok:
            block_reasons.extend(cal_errs)

    try:
        zp = machine.resolve_z_profile()
        eff_nb_thick = zp.book_thickness_mm
        eff_nozzle_clr = zp.nozzle_clearance_mm
    except Exception:
        eff_nb_thick = ps.notebook_thickness_mm
        eff_nozzle_clr = ps.nozzle_clearance_over_paper_at_pen_down_mm()

    pause_compat = (
        f"Verified firmware pause ({machine.pause_command}) + automatic XY homing & 3s dwell"
        if (machine.pause_firmware_verified and machine.pause_command in {"M0", "M25"})
        else (
            f"Automatic safe XY homing + 3s dwell (G4 P3000) in single combined file; manual pause {machine.pause_command} optional"
            if machine.pause_command in {"M0", "M25"}
            else "Automatic safe XY homing + 3s dwell (G4 P3000) in single combined G-code file (no M0/M25 wait required)"
        )
    )
    hw_ready = (len(block_reasons) == 0) and (export_target == "native_plotter")
    if export_target != "native_plotter":
        block_reasons.append("Inspection preview target is for viewing only; use Native Pen Plotter export for printer.")

    status_lbl, _ = ps.status_summary(
        gcode_valid=(validation_report.is_valid if validation_report else None),
        gcode_outdated=gcode_outdated,
    )
    return GCodeCompatibilityReport(
        target_printer=f"{machine.model_name} ({machine.name})",
        export_type=(
            "Native Pen Plotter G-code (.gcode)"
            if export_target == "native_plotter"
            else "Inspection & Preview Annotated Export (.gcode)"
        ),
        gcode_dialect=f"{machine.firmware_flavor} 2.x Metric Absolute (G21/G90, No Extrusion)",
        supported_commands=[c for c in all_cmds if c in MARLIN_FIRMWARE_SUPPORTED],
        unsupported_commands=unsupported_fw,
        heater_state=heater_state,
        heaters_verified_off=heaters_off,
        pen_nozzle_calibration_state=status_lbl,
        notebook_thickness_mm=eff_nb_thick,
        nozzle_clearance_mm=eff_nozzle_clr,
        multipass_config=(
            f"Overlap {machine.multipass_overlap_mm:.1f} mm | "
            f"Mode {'SINGLE_FILE (legacy SEPARATE_FILES bypassed)' if machine.pause_command == 'SEPARATE_FILES' else machine.pause_command}"
        ),
        pause_command_compatibility=pause_compat,
        hardware_execution_ready=hw_ready,
        hardware_block_reasons=list(dict.fromkeys(block_reasons)),
        slicer_preview_compatible=False,
        slicer_preview_note=(
            "Anycubic Slicer Next requires filament 3D-print metadata (;LAYER_CHANGE, E-axis extrusion, "
            "; prusaslicer_config) and may reject pure XY+Z pen-plotter G-code. Use Generic Viewer or "
            "HandWrite Studio Simulator instead; never inject fake extrusion for hardware."
        ),
        generic_viewer_compatible=bool(gcode_text.strip() and insp.extrusion_move_count == 0),
        generic_viewer_note="Compatible with HandWrite Studio Simulator and standard RS-274 / Marlin XYZ viewers.",
        printer_firmware_compatible=(not unsupported_fw and heaters_off),
        printer_firmware_note=(
            "Firmware commands valid for Anycubic Kobra 2 Neo; hardware ready."
            if hw_ready
            else ("Blocked: " + "; ".join(block_reasons))
        ),
    )
