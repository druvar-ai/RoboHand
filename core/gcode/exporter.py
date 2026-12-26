"""Shared single-file combined G-code export service.

Guarantees that every document export (1, 3, 5, 10+ pages and single- or multi-pass
jobs) writes strictly ONE combined `.gcode` file in sequential execution order,
bypassing any legacy SEPARATE_FILES fallback while preserving all safety checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from core.gcode.compatibility import ExportTarget, build_inspection_preview_gcode
from core.gcode.models import GeneratedGCode
from core.handwriting.page_config import PageConfig
from core.security import atomic_write_text

if TYPE_CHECKING:
    from core.gcode.validator import GCodeValidator
    from core.printer.machine_profile import MachineProfile


class GCodeExportError(RuntimeError):
    """Structured error raised when a G-code export gate blocks or fails."""

    def __init__(self, title: str, message: str, *, is_warning: bool = False) -> None:
        super().__init__(f"{title}: {message}")
        self.title = title
        self.message = message
        self.is_warning = is_warning


@dataclass(frozen=True)
class SingleGCodeExportResult:
    """Metadata describing a completed single-file combined G-code export."""

    file_path: Path
    filename: str
    directory: Path
    page_count: int
    pass_count: int
    pause_count: int
    byte_count: int
    export_target: ExportTarget
    pause_mode_summary: str


def resolve_single_file_pause_summary(
    generated: GeneratedGCode | None,
    machine: "MachineProfile | None" = None,
) -> str:
    """Return a clean UI description of transition handling in the single combined file."""
    cmd = generated.pause_command_used if generated is not None else (machine.pause_command if machine else "SINGLE_FILE")
    verified = bool(machine is not None and machine.pause_firmware_verified and cmd in {"M0", "M25"})
    if verified:
        return f"Single Combined ({cmd} verified + G28 X Y + 3s G4)"
    return "Single Combined (Auto G28 X Y + 3s G4 Wait)"


class CombinedGCodeExporter:
    """Canonical export service producing strictly ONE combined `.gcode` file per document."""

    def _verify_combined_integrity(self, generated: GeneratedGCode) -> None:
        text = generated.combined_gcode or ""
        if not text.strip():
            raise GCodeExportError(
                "Empty G-Code",
                "Generated combined G-code is empty and cannot be exported.",
            )

        if generated.page_count > 1:
            last_pos = -1
            for page_num in range(1, generated.page_count + 1):
                marker = f"; --- BEGIN PAGE {page_num} "
                pos = text.find(marker, last_pos + 1)
                if pos < 0:
                    raise GCodeExportError(
                        "Incomplete Combined G-Code",
                        f"Combined G-code is missing Page {page_num} of {generated.page_count}. "
                        "Regenerate & validate G-code before exporting.",
                    )
                last_pos = pos

        mp = generated.multipass_plan or {}
        planned_passes = mp.get("passes") if isinstance(mp, dict) else None
        if mp.get("requires_multipass") and isinstance(planned_passes, list) and planned_passes:
            last_pos = -1
            for pp in planned_passes:
                page_idx = int(pp.get("page_index", 0))
                pass_idx = int(pp.get("pass_index", 0))
                total_p = int(pp.get("total_passes_on_page", 1))
                marker = f"; --- BEGIN PAGE {page_idx + 1} PASS {pass_idx + 1} OF {total_p} "
                pos = text.find(marker, last_pos + 1)
                if pos < 0:
                    raise GCodeExportError(
                        "Incomplete Multi-Pass G-Code",
                        f"Combined G-code is missing Page {page_idx + 1} Pass {pass_idx + 1} of {total_p}. "
                        "Regenerate & validate G-code before exporting.",
                    )
                last_pos = pos

    def export_combined_gcode(
        self,
        *,
        generated: GeneratedGCode | None,
        dest_path: Path,
        machine: "MachineProfile | None",
        page_config: PageConfig,
        validator: "GCodeValidator",
        export_target: ExportTarget = "native_plotter",
        gcode_outdated: bool = False,
        preview_approved: bool = True,
    ) -> SingleGCodeExportResult:
        """Validate prerequisites and export ONE combined `.gcode` file to `dest_path`.

        Never splits pages or passes into multiple files, even if a legacy profile
        carries `pause_command="SEPARATE_FILES"` or `pause_firmware_verified=False`.
        """
        if generated is None:
            raise GCodeExportError(
                "Nothing Generated",
                "Generate & validate G-code first.",
                is_warning=True,
            )
        if gcode_outdated:
            raise GCodeExportError(
                "Outdated G-Code",
                "Document geometry changed since G-code was generated. Click 'Generate & Validate' first.",
                is_warning=True,
            )
        if not preview_approved:
            raise GCodeExportError(
                "Preview Approval Required",
                "Inspect and approve the handwriting preview before exporting G-code.",
                is_warning=True,
            )

        out_path = Path(dest_path)
        if out_path.suffix.lower() != ".gcode":
            out_path = out_path.with_suffix(".gcode")

        self._verify_combined_integrity(generated)

        if export_target == "inspection_preview":
            if machine is None:
                raise GCodeExportError(
                    "No Machine Profile",
                    "Select a machine profile first.",
                    is_warning=True,
                )
            content = build_inspection_preview_gcode(
                generated.combined_gcode,
                machine,
                generated=generated,
            )
        else:
            if machine is not None:
                pw, ph = page_config.effective_dimensions()
                is_mp = bool(
                    (generated.multipass_plan or {}).get("requires_multipass")
                    or generated.pass_count > generated.page_count
                )
                ready, reasons = validator.validate_export_readiness(
                    generated.combined_gcode,
                    machine,
                    paper_width_mm=pw,
                    paper_height_mm=ph,
                    margin_left_mm=page_config.margin_left_mm,
                    margin_right_mm=page_config.margin_right_mm,
                    margin_top_mm=page_config.margin_top_mm,
                    margin_bottom_mm=page_config.margin_bottom_mm,
                    orientation=page_config.orientation,
                    is_multipass=is_mp,
                    require_verified_profile=False,
                )
                if not ready:
                    raise GCodeExportError(
                        "Export Blocked — Safety Validation Failed",
                        "Cannot export G-code until all safety checks pass:\n\n• " + "\n• ".join(reasons),
                        is_warning=False,
                    )
            content = generated.combined_gcode

        atomic_write_text(out_path, content)
        return SingleGCodeExportResult(
            file_path=out_path,
            filename=out_path.name,
            directory=out_path.parent,
            page_count=generated.page_count,
            pass_count=generated.pass_count,
            pause_count=generated.pause_count,
            byte_count=len(content.encode("utf-8")),
            export_target=export_target,
            pause_mode_summary=resolve_single_file_pause_summary(generated, machine),
        )
