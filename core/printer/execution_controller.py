"""Safety-critical document execution, homing verification, state tracking, and controlled recovery."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from core.exceptions import HandWriteError, MachineConfigError
from core.gcode.models import GeneratedGCode
from core.printer.homing_safety import evaluate_homing_safety
from core.printer.machine_profile import MachineProfile
from core.security import atomic_write_text

logger = logging.getLogger(__name__)

_PARAM_RE = re.compile(r"([A-Z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
_BEGIN_PAGE_RE = re.compile(
    r"^;\s*---\s*BEGIN PAGE\s+(\d+)\s*\(Book=([+-]?\d+(?:\.\d+)?)\s*mm",
    re.IGNORECASE,
)
_BEGIN_PASS_RE = re.compile(
    r"^;\s*---\s*BEGIN PAGE\s+(\d+)\s+PASS\s+(\d+)\s+OF\s+(\d+)",
    re.IGNORECASE,
)

SectionDisposition = Literal[
    "untouched",
    "partial_interrupted",
    "completed",
    "reconciled_skip_to_next",
    "reconciled_retry_section",
]

PartialReconciliationAction = Literal[
    "finish_manually_skip_to_next",
    "reprint_after_paper_reset",
]

ExecutionPhase = Literal[
    "idle",
    "startup",
    "pre_transition_lift",
    "homing",
    "waiting_3s",
    "post_home_coord_setup",
    "travel_to_start",
    "positioning_touch",
    "handwriting_active",
    "section_finishing",
    "end_sequence",
    "halted",
    "completed",
    "completed_partial",
]


class ExecutionSafetyError(HandWriteError):
    """Raised when unsafe motion, homing failure, or pen-lift uncertainty halts execution."""


class SafetyRecoveryError(ExecutionSafetyError):
    """Raised when recovery or resume is attempted without verified machine/document reconciliation."""


class PrinterCommunicationError(ExecutionSafetyError):
    """Raised on serial/printer timeout, disconnection, or malformed response."""


class ExecutionSectionSpec(BaseModel):
    """Single trackable writing section (pass or single-pass page) within the combined job."""

    global_section_index: int = Field(ge=0)
    page_index: int = Field(ge=0)
    section_index_on_page: int = Field(ge=0)
    book_thickness_mm: float = 0.0
    z_down_mm: float
    z_up_mm: float
    z_safe_mm: float
    next_start_xy_mm: tuple[float, float] | None = None
    requires_pre_transition_homing: bool = False
    commands: list[str] = Field(default_factory=list)
    status: Literal["pending", "transitioning", "in_progress", "completed", "failed", "interrupted", "blocked", "skipped"] = "pending"


class DocumentExecutionPlan(BaseModel):
    """Ordered combined-document execution plan decomposed into verifiable sections."""

    job_id: str
    page_count: int = Field(ge=1)
    section_count: int = Field(ge=1)
    startup_commands: list[str] = Field(default_factory=list)
    sections: list[ExecutionSectionSpec] = Field(default_factory=list)
    end_commands: list[str] = Field(default_factory=list)


class DocumentExecutionState(BaseModel):
    """Full authoritative execution state for tracking, persistence, and controlled recovery."""

    job_id: str
    status: Literal[
        "idle",
        "running",
        "halted_error",
        "interrupted",
        "awaiting_recovery",
        "completed",
        "completed_partial",
    ] = "idle"
    current_page_index: int = 0
    current_section_index: int = 0
    current_global_section_index: int = 0
    current_execution_phase: ExecutionPhase = "idle"
    commands_executed_in_section: int = 0
    section_total_commands: int = 0
    last_completed_global_section_index: int | None = None
    completed_section_indices: list[int] = Field(default_factory=list)
    skipped_section_indices: list[int] = Field(default_factory=list)
    interrupted_section_indices: list[int] = Field(default_factory=list)
    section_states: dict[int, SectionDisposition] = Field(default_factory=dict)
    reconciled_partial_sections: dict[int, PartialReconciliationAction] = Field(default_factory=dict)
    reconciliation_notes: dict[int, str] = Field(default_factory=dict)
    total_required_sections: int = 0
    total_required_pages: int = 0
    next_section_start_xy_mm: tuple[float, float] | None = None
    homing_completed: bool = False
    pen_lift_verified: bool = False
    coordinate_integrity_verified: bool = False
    pen_state: Literal["lifted_safe", "pen_up", "pen_down", "uncertain"] = "uncertain"
    wait_3s_completed: bool = False
    positioning_touch_performed: bool = False
    handwriting_started: bool = False
    positioning_mode: Literal["G90", "G91", "uncertain"] = "uncertain"
    units_mode: Literal["G21", "G20", "uncertain"] = "uncertain"
    current_feedrate_mm_min: float | None = None
    current_xy_mm: tuple[float, float] | None = None
    current_z_mm: float | None = None
    failure_code: str = ""
    failure_message: str = ""
    failed_operation: str = ""
    recovery_required: bool = False
    inspection_confirmed: bool = False
    physical_obstruction_cleared: bool = False
    rehoming_verified: bool = False
    next_position_verified: bool = False
    last_updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def touch_timestamp(self) -> None:
        self.last_updated_at = datetime.now(timezone.utc).isoformat()

    def unresolved_partial_sections(self) -> list[int]:
        """Return ordered indices of interrupted sections that still require operator reconciliation."""
        return sorted(
            idx
            for idx, disp in self.section_states.items()
            if disp == "partial_interrupted"
        )

    def untouched_sections(self) -> list[int]:
        """Return ordered indices of sections that have never begun execution."""
        return sorted(
            idx
            for idx, disp in self.section_states.items()
            if disp == "untouched"
        )


class PrinterTransport(Protocol):
    """Minimal hardware/simulated transport interface for verified line-by-line execution."""

    def send_line(self, command: str) -> str: ...
    def query_position(self) -> tuple[float, float, float] | None: ...
    def is_connected(self) -> bool: ...


@dataclass
class SimulatedPrinterTransport:
    """Stateful Marlin Kobra 2 Neo simulator with deterministic fault-injection hooks for tests."""

    x_mm: float = 0.0
    y_mm: float = 0.0
    z_mm: float = 15.0
    home_x_mm: float = 0.0
    home_y_mm: float = 0.0
    feedrate_mm_min: float = 3000.0
    absolute_mode: bool = True
    metric_units: bool = True
    connected: bool = True
    bed_width_mm: float = 220.0
    bed_depth_mm: float = 220.0
    max_z_mm: float = 250.0
    min_z_mm: float = 0.0
    command_log: list[str] = field(default_factory=list)
    fail_on_substring: str | None = None
    fail_error_text: str = "Error:Printer halted"
    timeout_on_substring: str | None = None
    disconnect_after_commands: int | None = None
    interrupt_after_commands: int | None = None
    stuck_pen_z_mm: float | None = None
    bad_homing_xy: tuple[float, float] | None = None
    homing_error_on_call: int | None = None
    return_none_on_query: bool = False
    return_none_after_commands: int | None = None
    return_none_on_query_after_homing: bool = False
    has_malformed_position: bool = False
    malformed_position_value: Any = None
    malformed_after_commands: int | None = None
    _homing_calls: int = 0

    def is_connected(self) -> bool:
        return self.connected

    def query_position(self) -> tuple[float, float, float] | None:
        if not self.connected:
            raise PrinterCommunicationError("Printer disconnected; cannot query position.")
        if self.return_none_on_query:
            return None
        if self.return_none_after_commands is not None and len(self.command_log) >= self.return_none_after_commands:
            return None
        if self.return_none_on_query_after_homing and self._homing_calls > 0:
            return None
        if self.has_malformed_position and (
            self.malformed_after_commands is None or len(self.command_log) >= self.malformed_after_commands
        ):
            return self.malformed_position_value  # type: ignore[return-value]
        return (round(self.x_mm, 3), round(self.y_mm, 3), round(self.z_mm, 3))

    def send_line(self, command: str) -> str:
        code = command.split(";", 1)[0].strip()
        if not self.connected:
            raise PrinterCommunicationError("Printer connection lost before command execution.")
        if self.disconnect_after_commands is not None and len(self.command_log) >= self.disconnect_after_commands:
            self.connected = False
            raise PrinterCommunicationError("Serial connection dropped unexpectedly during job.")
        if self.interrupt_after_commands is not None and len(self.command_log) >= self.interrupt_after_commands:
            self.connected = False
            raise PrinterCommunicationError("Simulated power loss / execution interruption.")
        if self.timeout_on_substring and self.timeout_on_substring in code:
            raise PrinterCommunicationError(f"Communication timeout waiting for ok on '{code}'.")
        if self.fail_on_substring and self.fail_on_substring in code:
            return self.fail_error_text

        self.command_log.append(code)
        upper = code.upper()
        if not upper or upper.startswith("M117"):
            return "ok"
        tokens = upper.split()
        cmd = tokens[0]
        if cmd == "G21":
            self.metric_units = True
            return "ok"
        if cmd == "G20":
            self.metric_units = False
            return "ok"
        if cmd == "G90":
            self.absolute_mode = True
            return "ok"
        if cmd == "G91":
            self.absolute_mode = False
            return "ok"
        if cmd == "G28":
            self._homing_calls += 1
            if self.homing_error_on_call is not None and self._homing_calls >= self.homing_error_on_call:
                return "Error:Homing failed - endstop not triggered"
            if self.bad_homing_xy is not None:
                self.x_mm, self.y_mm = self.bad_homing_xy
                return "ok"
            axes = tokens[1:]
            if not axes or "X" in axes:
                self.x_mm = float(self.home_x_mm)
            if not axes or "Y" in axes:
                self.y_mm = float(self.home_y_mm)
            if not axes or "Z" in axes:
                self.z_mm = 0.0
            return "ok"
        if cmd in {"G0", "G1"}:
            params = {m.group(1): float(m.group(2)) for m in _PARAM_RE.finditer(upper)}
            nx = params["X"] if ("X" in params and self.absolute_mode) else (self.x_mm + params.get("X", 0.0))
            ny = params["Y"] if ("Y" in params and self.absolute_mode) else (self.y_mm + params.get("Y", 0.0))
            nz = params["Z"] if ("Z" in params and self.absolute_mode) else (self.z_mm + params.get("Z", 0.0))
            if self.stuck_pen_z_mm is not None and "Z" in params and params["Z"] > self.z_mm:
                # Mechanical stall: Z stays stuck low
                nz = self.stuck_pen_z_mm
            if nx < 0.0 or nx > self.bed_width_mm or ny < 0.0 or ny > self.bed_depth_mm:
                return f"Error:Move outside XY limits ({nx:.2f}, {ny:.2f})"
            if nz < self.min_z_mm or nz > self.max_z_mm:
                return f"Error:Move outside Z limits ({nz:.2f})"
            self.x_mm, self.y_mm, self.z_mm = nx, ny, nz
            if "F" in params:
                self.feedrate_mm_min = params["F"]
            return "ok"
        return "ok"


def _extract_first_xy(commands: list[str]) -> tuple[float, float] | None:
    for ln in commands:
        code = ln.split(";", 1)[0].strip().upper()
        if code.startswith(("G0 ", "G1 ")):
            params = {m.group(1): float(m.group(2)) for m in _PARAM_RE.finditer(code)}
            if "X" in params and "Y" in params:
                return (params["X"], params["Y"])
    return None


def build_execution_plan_from_gcode(
    generated: GeneratedGCode,
    machine: MachineProfile,
    *,
    job_id: str = "job",
) -> DocumentExecutionPlan:
    """Parse combined validated G-code into ordered trackable sections with expected coordinates and transitions."""
    lines = generated.combined_gcode.splitlines()
    startup_cmds: list[str] = []
    end_cmds: list[str] = []
    raw_sections: list[tuple[int, int, float, list[str]]] = []

    cur_page_idx = 0
    cur_sec_on_page = 0
    cur_book_mm = (
        generated.z_profiles_by_page[0]["book_thickness_mm"]
        if generated.z_profiles_by_page
        else machine.paper_thickness_mm
    )
    in_section = False
    has_multipass_markers = any(_BEGIN_PASS_RE.match(ln.strip()) for ln in lines)
    expected_sections = (
        sum(1 for ln in lines if _BEGIN_PASS_RE.match(ln.strip()))
        if has_multipass_markers
        else sum(1 for ln in lines if _BEGIN_PAGE_RE.match(ln.strip()))
    )
    cur_cmds: list[str] = []
    saw_any_section = False
    seen_transition_cmds: list[str] = []
    collecting_end = False

    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        m_pg = _BEGIN_PAGE_RE.match(s)
        if m_pg:
            cur_page_idx = max(0, int(m_pg.group(1)) - 1)
            cur_book_mm = float(m_pg.group(2))
            if not has_multipass_markers:
                cur_sec_on_page = 0
                in_section = True
                saw_any_section = True
                cur_cmds = [*seen_transition_cmds]
                seen_transition_cmds.clear()
            continue
        m_ps = _BEGIN_PASS_RE.match(s)
        if m_ps:
            cur_page_idx = max(0, int(m_ps.group(1)) - 1)
            cur_sec_on_page = max(0, int(m_ps.group(2)) - 1)
            in_section = True
            saw_any_section = True
            cur_cmds = [*seen_transition_cmds]
            seen_transition_cmds.clear()
            continue
        if s.startswith("; --- END PAGE") and not has_multipass_markers:
            if in_section:
                raw_sections.append((cur_page_idx, cur_sec_on_page, cur_book_mm, list(cur_cmds)))
                cur_cmds.clear()
                in_section = False
                if len(raw_sections) >= expected_sections:
                    collecting_end = True
            continue
        if s.startswith("; --- END PAGE") and "PASS" in s.upper():
            if in_section:
                raw_sections.append((cur_page_idx, cur_sec_on_page, cur_book_mm, list(cur_cmds)))
                cur_cmds.clear()
                in_section = False
                if len(raw_sections) >= expected_sections:
                    collecting_end = True
            continue
        if "; --- END PAGE " in s and has_multipass_markers:
            continue
        if s.startswith("; ---"):
            continue

        code = s.split(";", 1)[0].strip()
        if not code:
            continue
        if not saw_any_section:
            startup_cmds.append(s)
        elif in_section:
            cur_cmds.append(s)
        elif collecting_end:
            end_cmds.append(s)
        else:
            seen_transition_cmds.append(s)

    sections: list[ExecutionSectionSpec] = []
    for g_idx, (p_idx, s_idx, b_mm, cmds) in enumerate(raw_sections):
        zp = machine.resolve_z_profile(b_mm)
        sections.append(
            ExecutionSectionSpec(
                global_section_index=g_idx,
                page_index=p_idx,
                section_index_on_page=s_idx,
                book_thickness_mm=zp.book_thickness_mm,
                z_down_mm=zp.pen_down_z_mm,
                z_up_mm=zp.pen_up_z_mm,
                z_safe_mm=zp.safe_travel_z_mm,
                next_start_xy_mm=_extract_first_xy(cmds),
                requires_pre_transition_homing=(g_idx > 0),
                commands=cmds,
            )
        )

    return DocumentExecutionPlan(
        job_id=job_id,
        page_count=generated.page_count,
        section_count=len(sections),
        startup_commands=startup_cmds,
        sections=sections,
        end_commands=end_cmds,
    )


class SafeDocumentExecutor:
    """Executes combined G-code safely with homing checks, coordinate validation, and fault recovery."""

    def __init__(self, *, state_path: Path | None = None) -> None:
        self.state_path = state_path

    def save_state(self, state: DocumentExecutionState) -> None:
        state.touch_timestamp()
        if self.state_path is not None:
            atomic_write_text(self.state_path, state.model_dump_json(indent=2))

    @staticmethod
    def _ensure_partial_section_recorded(state: DocumentExecutionState) -> None:
        g_idx = state.current_global_section_index
        if state.section_states.get(g_idx) == "completed":
            return
        mid_section_phases = {
            "travel_to_start",
            "positioning_touch",
            "handwriting_active",
            "section_finishing",
        }
        if (
            state.handwriting_started
            or state.positioning_touch_performed
            or state.current_execution_phase in mid_section_phases
            or (state.section_states.get(g_idx) == "partial_interrupted")
        ):
            state.section_states[g_idx] = "partial_interrupted"
            if g_idx not in state.interrupted_section_indices:
                state.interrupted_section_indices.append(g_idx)

    @classmethod
    def load_for_recovery(cls, state_path: Path) -> DocumentExecutionState:
        """Load persisted execution state; any non-completed state requires verified manual recovery."""
        raw = Path(state_path).read_text(encoding="utf-8")
        st = DocumentExecutionState.model_validate_json(raw)
        if st.status not in {"completed", "completed_partial"}:
            st.status = "awaiting_recovery"
            st.homing_completed = False
            st.pen_lift_verified = False
            st.coordinate_integrity_verified = False
            st.pen_state = "uncertain"
            st.recovery_required = True
            st.inspection_confirmed = False
            st.physical_obstruction_cleared = False
            st.rehoming_verified = False
            st.next_position_verified = False
            cls._ensure_partial_section_recorded(st)
            if not st.failure_code:
                st.failure_code = "POWER_LOSS_INTERRUPTED"
                st.failure_message = (
                    "Execution was interrupted or power was lost. Inspect printer, reconcile any partial section, "
                    "re-home safely, and verify next starting coordinate before resuming."
                )
        return st

    @classmethod
    def mark_interrupted(
        cls,
        state: DocumentExecutionState,
        reason: str = "Execution interrupted or power loss occurred.",
    ) -> DocumentExecutionState:
        state.status = "interrupted"
        state.homing_completed = False
        state.pen_lift_verified = False
        state.coordinate_integrity_verified = False
        state.pen_state = "uncertain"
        state.recovery_required = True
        state.inspection_confirmed = False
        state.physical_obstruction_cleared = False
        state.rehoming_verified = False
        state.next_position_verified = False
        state.failure_code = "POWER_LOSS_INTERRUPTED"
        state.failure_message = reason
        cls._ensure_partial_section_recorded(state)
        state.touch_timestamp()
        return state

    def _halt(
        self,
        state: DocumentExecutionState,
        machine: MachineProfile,
        transport: PrinterTransport | None,
        *,
        code: str,
        operation: str,
        message: str,
        attempt_safe_lift_z: float | None = None,
    ) -> ExecutionSafetyError:
        state.status = "halted_error"
        state.current_execution_phase = "halted"
        state.failure_code = code
        state.failed_operation = operation
        state.failure_message = message
        state.recovery_required = True
        if code in {"HOMING_FAILURE", "COMM_TIMEOUT", "DISCONNECTED", "POWER_LOSS_INTERRUPTED"}:
            state.homing_completed = False
        if code in {"PEN_LIFT_FAILURE", "COMM_TIMEOUT", "DISCONNECTED", "POWER_LOSS_INTERRUPTED"}:
            state.pen_lift_verified = False
            state.pen_state = "uncertain"
        state.coordinate_integrity_verified = False
        state.inspection_confirmed = False
        state.physical_obstruction_cleared = False
        state.rehoming_verified = False
        state.next_position_verified = False
        self._ensure_partial_section_recorded(state)

        if attempt_safe_lift_z is not None and transport is not None and transport.is_connected():
            state.pen_lift_verified = False
            state.pen_state = "uncertain"
            try:
                resp = transport.send_line(f"G0 Z{attempt_safe_lift_z:.3f} F{machine.z_speed_mm_min:.0f}")
                if resp.strip().lower().startswith("ok"):
                    transport.send_line("M400")
                    pos = transport.query_position()
                    if (
                        pos is not None
                        and isinstance(pos, (tuple, list))
                        and len(pos) == 3
                        and not any(isinstance(v, bool) for v in pos)
                    ):
                        pz = float(pos[2])
                        if math.isfinite(pz) and machine.min_allowed_z_mm <= pz <= machine.max_z_mm and pz >= attempt_safe_lift_z - 0.05:
                            state.current_z_mm = pz
                            state.pen_state = "lifted_safe"
                            state.pen_lift_verified = True
            except Exception:
                state.pen_state = "uncertain"
                state.pen_lift_verified = False
        self.save_state(state)
        return ExecutionSafetyError(f"[{code}] {operation}: {message}")

    def _validate_position_response(
        self,
        pos: Any,
        state: DocumentExecutionState,
        machine: MachineProfile,
        *,
        failure_code: str,
        operation: str,
        z_uncertain_on_fail: bool = False,
    ) -> tuple[float, float, float]:
        if pos is None:
            if z_uncertain_on_fail:
                state.pen_state = "uncertain"
                state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code=failure_code,
                operation=operation,
                message="Printer returned missing position feedback (None) instead of verified coordinates.",
            )
        if not isinstance(pos, (tuple, list)) or len(pos) != 3 or any(isinstance(v, bool) for v in pos):
            if z_uncertain_on_fail:
                state.pen_state = "uncertain"
                state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code=failure_code,
                operation=operation,
                message=f"Printer returned malformed position feedback: {pos!r}.",
            )
        try:
            px, py, pz = float(pos[0]), float(pos[1]), float(pos[2])
        except (TypeError, ValueError) as exc:
            if z_uncertain_on_fail:
                state.pen_state = "uncertain"
                state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code=failure_code,
                operation=operation,
                message=f"Printer returned non-numeric position feedback {pos!r}: {exc}",
            ) from exc

        if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
            if z_uncertain_on_fail:
                state.pen_state = "uncertain"
                state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code=failure_code,
                operation=operation,
                message=f"Printer returned non-finite coordinates ({px}, {py}, {pz}).",
            )

        if (
            px < 0.0
            or px > machine.bed_width_mm
            or py < 0.0
            or py > machine.bed_depth_mm
            or pz < machine.min_allowed_z_mm
            or pz > machine.max_z_mm
        ):
            if z_uncertain_on_fail:
                state.pen_state = "uncertain"
                state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code=failure_code,
                operation=operation,
                message=(
                    f"Reported position ({px:.3f}, {py:.3f}, {pz:.3f}) is outside verified limits "
                    f"X[0..{machine.bed_width_mm:.1f}] Y[0..{machine.bed_depth_mm:.1f}] "
                    f"Z[{machine.min_allowed_z_mm:.1f}..{machine.max_z_mm:.1f}]."
                ),
            )
        return (px, py, pz)

    def _send_verified_command(
        self,
        line: str,
        state: DocumentExecutionState,
        machine: MachineProfile,
        transport: PrinterTransport,
        *,
        operation: str,
        safe_lift_z: float,
    ) -> str:
        code_part = line.split(";", 1)[0].strip()
        if not code_part:
            return "ok"
        upper = code_part.upper()
        cmd = upper.split()[0]

        if cmd in {"G91", "G92", "G20"}:
            raise self._halt(
                state,
                machine,
                transport,
                code="COORDINATE_INTEGRITY_ERROR",
                operation=operation,
                message=f"Unsafe coordinate mode command '{cmd}' blocked before execution.",
                attempt_safe_lift_z=safe_lift_z if state.pen_state == "pen_down" else None,
            )

        if cmd in {"G0", "G1"}:
            params = {m.group(1): float(m.group(2)) for m in _PARAM_RE.finditer(upper)}
            if "X" in params:
                xv = params["X"]
                if xv < 0.0 or xv > machine.bed_width_mm:
                    raise self._halt(
                        state,
                        machine,
                        transport,
                        code="AXIS_LIMIT_ERROR",
                        operation=operation,
                        message=f"Command '{code_part}' X={xv:.3f} exceeds bed [0, {machine.bed_width_mm:.1f}].",
                        attempt_safe_lift_z=safe_lift_z if state.pen_state == "pen_down" else None,
                    )
            if "Y" in params:
                yv = params["Y"]
                if yv < 0.0 or yv > machine.bed_depth_mm:
                    raise self._halt(
                        state,
                        machine,
                        transport,
                        code="AXIS_LIMIT_ERROR",
                        operation=operation,
                        message=f"Command '{code_part}' Y={yv:.3f} exceeds bed [0, {machine.bed_depth_mm:.1f}].",
                        attempt_safe_lift_z=safe_lift_z if state.pen_state == "pen_down" else None,
                    )
            if "Z" in params:
                zv = params["Z"]
                if zv < machine.min_allowed_z_mm or zv > machine.max_z_mm:
                    raise self._halt(
                        state,
                        machine,
                        transport,
                        code="AXIS_LIMIT_ERROR",
                        operation=operation,
                        message=f"Command '{code_part}' Z={zv:.3f} exceeds limits [{machine.min_allowed_z_mm:.1f}, {machine.max_z_mm:.1f}].",
                        attempt_safe_lift_z=None,
                    )

        if not transport.is_connected():
            state.pen_state = "uncertain"
            state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code="DISCONNECTED",
                operation=operation,
                message="Printer disconnected before command could be sent.",
            )

        try:
            resp = transport.send_line(code_part)
        except PrinterCommunicationError as exc:
            state.pen_state = "uncertain"
            state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code="COMM_TIMEOUT",
                operation=operation,
                message=str(exc),
            ) from exc

        if not resp.strip().lower().startswith("ok"):
            raise self._halt(
                state,
                machine,
                transport,
                code="HOMING_FAILURE" if cmd == "G28" else "AXIS_LIMIT_ERROR",
                operation=operation,
                message=f"Printer rejected '{code_part}' with response: {resp}",
                attempt_safe_lift_z=None if cmd == "G0" and "Z" in upper else safe_lift_z,
            )

        # Track authoritative state updates strictly after confirmed "ok" (G28 XY deferred to _verify_post_homing)
        if cmd == "G21":
            state.units_mode = "G21"
        elif cmd == "G90":
            state.positioning_mode = "G90"
        elif cmd in {"G0", "G1"}:
            params = {m.group(1): float(m.group(2)) for m in _PARAM_RE.finditer(upper)}
            if state.current_xy_mm is not None:
                cx, cy = state.current_xy_mm
                state.current_xy_mm = (params.get("X", cx), params.get("Y", cy))
            elif "X" in params and "Y" in params:
                state.current_xy_mm = (params["X"], params["Y"])
            if "Z" in params:
                state.current_z_mm = params["Z"]
            if "F" in params:
                state.current_feedrate_mm_min = params["F"]
        return resp

    def _verify_safe_pen_lift(
        self,
        state: DocumentExecutionState,
        machine: MachineProfile,
        transport: PrinterTransport,
        *,
        z_safe: float,
        min_required_up_z: float,
        operation: str,
    ) -> None:
        state.pen_lift_verified = False
        state.pen_state = "uncertain"
        self.save_state(state)

        self._send_verified_command(
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
            state,
            machine,
            transport,
            operation=operation,
            safe_lift_z=z_safe,
        )
        self._send_verified_command("M400", state, machine, transport, operation=operation, safe_lift_z=z_safe)
        try:
            pos = transport.query_position()
        except PrinterCommunicationError as exc:
            state.pen_state = "uncertain"
            state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code="PEN_LIFT_FAILURE",
                operation=operation,
                message=f"Could not query lifted pen Z position after lift: {exc}",
            ) from exc

        px, py, pz = self._validate_position_response(
            pos,
            state,
            machine,
            failure_code="PEN_LIFT_FAILURE",
            operation=operation,
            z_uncertain_on_fail=True,
        )
        req_z = max(float(min_required_up_z), float(z_safe))
        if pz < req_z - 0.05:
            state.pen_state = "uncertain"
            state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code="PEN_LIFT_FAILURE",
                operation=operation,
                message=(
                    f"Pen lift verification failed: confirmed Z={pz:.3f} mm is below required safe threshold "
                    f"{req_z:.3f} mm. XY movement and homing blocked."
                ),
            )
        state.current_xy_mm = (px, py)
        state.current_z_mm = pz
        state.pen_state = "lifted_safe"
        state.pen_lift_verified = True
        self.save_state(state)

    def _verify_post_homing(
        self,
        state: DocumentExecutionState,
        machine: MachineProfile,
        transport: PrinterTransport,
        *,
        z_safe: float,
        min_safe_z: float | None = None,
        operation: str,
    ) -> None:
        state.homing_completed = False
        state.coordinate_integrity_verified = False
        self.save_state(state)

        try:
            exp_hx, exp_hy = machine.expected_home_xy()
        except MachineConfigError as exc:
            raise self._halt(
                state,
                machine,
                transport,
                code="HOMING_FAILURE",
                operation=operation,
                message=f"Cannot verify post-homing position without confirmed machine reference: {exc}",
                attempt_safe_lift_z=None,
            ) from exc

        self._send_verified_command("G28 X Y", state, machine, transport, operation=operation, safe_lift_z=z_safe)
        self._send_verified_command("M400", state, machine, transport, operation=operation, safe_lift_z=z_safe)
        try:
            pos = transport.query_position()
        except PrinterCommunicationError as exc:
            raise self._halt(
                state,
                machine,
                None,
                code="HOMING_FAILURE",
                operation=operation,
                message=f"Lost communication verifying home coordinates after G28 X Y: {exc}",
            ) from exc

        px, py, pz = self._validate_position_response(
            pos,
            state,
            machine,
            failure_code="HOMING_FAILURE",
            operation=operation,
            z_uncertain_on_fail=False,
        )
        req_safe = float(min_safe_z) if min_safe_z is not None else float(z_safe)
        if pz < req_safe - 0.05:
            state.pen_state = "uncertain"
            state.pen_lift_verified = False
            raise self._halt(
                state,
                machine,
                None,
                code="HOMING_FAILURE",
                operation=operation,
                message=(
                    f"Homing safety check failed: post-homing Z={pz:.3f} mm fell below required clearance "
                    f"{req_safe:.3f} mm."
                ),
            )
        if abs(px - exp_hx) > 1.0 or abs(py - exp_hy) > 1.0:
            raise self._halt(
                state,
                machine,
                transport,
                code="HOMING_FAILURE",
                operation=operation,
                message=(
                    f"Homing verification failed: reported XY=({px:.2f}, {py:.2f}) mm, "
                    f"expected configured machine home ({exp_hx:.2f}, {exp_hy:.2f}) mm."
                ),
                attempt_safe_lift_z=z_safe,
            )

        state.current_xy_mm = (px, py)
        state.current_z_mm = pz
        state.homing_completed = True
        self.save_state(state)

    def _run_homing_step(
        self,
        *,
        cmd_line: str,
        state: DocumentExecutionState,
        machine: MachineProfile,
        transport: PrinterTransport,
        book_thickness_mm: float | None,
        z_safe: float,
        z_up: float,
        next_target_xy: tuple[float, float] | None,
        operation: str,
        allow_z_home_on_bare_bed: bool = False,
    ) -> None:
        state.current_execution_phase = "pre_transition_lift"
        self.save_state(state)

        assess = evaluate_homing_safety(
            machine,
            book_thickness_mm=book_thickness_mm,
            z_lift_mm=z_safe,
            current_xy=state.current_xy_mm,
            next_target_xy=next_target_xy,
            allow_z_home_on_bare_bed=allow_z_home_on_bare_bed,
        )
        if not assess.is_safe:
            raise self._halt(
                state,
                machine,
                transport,
                code=assess.reason_code,
                operation=f"{operation}_safety_check",
                message="; ".join(assess.block_reasons),
            )

        self._verify_safe_pen_lift(
            state,
            machine,
            transport,
            z_safe=z_safe,
            min_required_up_z=z_up,
            operation=f"{operation}_pre_homing_lift",
        )
        state.current_execution_phase = "homing"
        self.save_state(state)
        self._verify_post_homing(
            state,
            machine,
            transport,
            z_safe=z_safe,
            min_safe_z=z_up,
            operation=operation,
        )

    @staticmethod
    def _resolve_resume_start_index(state: DocumentExecutionState, plan: DocumentExecutionPlan) -> int:
        # Ensure all sections exist in state map cleanly
        for i in range(plan.section_count):
            state.section_states.setdefault(i, "untouched")

        unresolved = state.unresolved_partial_sections()
        if unresolved:
            raise SafetyRecoveryError(
                f"Cannot resume execution: interrupted/partial section(s) {unresolved} require explicit operator "
                "reconciliation ('finish_manually_skip_to_next' or 'reprint_after_paper_reset') first. "
                "Refusing silent restart or silent skip."
            )

        # Pick earliest section that is NOT completed and NOT explicitly reconciled-skipped
        start_idx = plan.section_count
        for i in range(plan.section_count):
            disp = state.section_states.get(i, "untouched")
            if disp not in {"completed", "reconciled_skip_to_next"}:
                start_idx = i
                break
        return start_idx

    def execute_plan(
        self,
        plan: DocumentExecutionPlan,
        machine: MachineProfile,
        transport: PrinterTransport,
        *,
        existing_state: DocumentExecutionState | None = None,
    ) -> DocumentExecutionState:
        """Execute combined plan safely with live state tracking, homing checks, and recovery enforcement."""
        state = existing_state or DocumentExecutionState(
            job_id=plan.job_id,
            total_required_sections=plan.section_count,
            total_required_pages=plan.page_count,
        )
        for i in range(plan.section_count):
            state.section_states.setdefault(i, "untouched")

        if (
            state.recovery_required
            or state.status in {"halted_error", "interrupted", "awaiting_recovery"}
        ) and not (
            state.inspection_confirmed
            and state.physical_obstruction_cleared
            and state.rehoming_verified
            and state.next_position_verified
        ):
            raise SafetyRecoveryError(
                f"Cannot resume execution while recovery is required ({state.failure_code}): "
                "physical inspection, safe re-homing, and next coordinate verification must be completed first."
            )

        start_idx = self._resolve_resume_start_index(state, plan)

        state.status = "running"
        state.failure_code = ""
        state.failure_message = ""
        state.failed_operation = ""
        state.total_required_sections = plan.section_count
        state.total_required_pages = plan.page_count
        self.save_state(state)

        # Startup sequence when starting or retrying section 0 cleanly
        if start_idx == 0:
            state.current_execution_phase = "startup"
            self.save_state(state)
            first_sec = plan.sections[0] if plan.sections else None
            first_safe = first_sec.z_safe_mm if first_sec else machine.effective_safe_z()
            first_up = first_sec.z_up_mm if first_sec else machine.effective_z_pen_up()
            first_book = first_sec.book_thickness_mm if first_sec else None
            first_xy = first_sec.next_start_xy_mm if first_sec else None
            skip_next_m400 = False
            for ln in plan.startup_commands:
                code = ln.split(";", 1)[0].strip()
                if not code:
                    continue
                if skip_next_m400 and code.upper() == "M400":
                    skip_next_m400 = False
                    continue
                skip_next_m400 = False
                if code.upper().startswith("G28"):
                    self._run_homing_step(
                        cmd_line=code,
                        state=state,
                        machine=machine,
                        transport=transport,
                        book_thickness_mm=first_book,
                        z_safe=first_safe,
                        z_up=first_up,
                        next_target_xy=first_xy,
                        operation="startup_homing",
                        allow_z_home_on_bare_bed=("Z" in code.upper().split()[1:]),
                    )
                    skip_next_m400 = True
                    continue
                self._send_verified_command(
                    ln,
                    state,
                    machine,
                    transport,
                    operation="startup_sequence",
                    safe_lift_z=first_safe,
                )
            state.units_mode = "G21"
            state.positioning_mode = "G90"
            self.save_state(state)

        for sec in plan.sections:
            g_idx = sec.global_section_index
            disp = state.section_states.get(g_idx, "untouched")
            if disp == "completed":
                if g_idx < start_idx:
                    continue
                raise SafetyRecoveryError(
                    f"Refusing duplicate execution of already-completed section {g_idx}."
                )
            if disp == "reconciled_skip_to_next":
                sec.status = "skipped"
                if g_idx not in state.skipped_section_indices:
                    state.skipped_section_indices.append(g_idx)
                continue
            if disp == "partial_interrupted":
                raise SafetyRecoveryError(
                    f"Refusing silent restart of partially executed section {g_idx}; reconcile first."
                )

            state.current_global_section_index = g_idx
            state.current_page_index = sec.page_index
            state.current_section_index = sec.section_index_on_page
            state.next_section_start_xy_mm = sec.next_start_xy_mm
            state.commands_executed_in_section = 0
            state.section_total_commands = len(sec.commands)
            state.current_execution_phase = "pre_transition_lift" if sec.requires_pre_transition_homing else "travel_to_start"
            if sec.requires_pre_transition_homing:
                state.homing_completed = False
                state.coordinate_integrity_verified = False
                state.wait_3s_completed = False
                state.positioning_touch_performed = False
                state.handwriting_started = False
            elif disp == "reconciled_retry_section":
                state.wait_3s_completed = False
                state.positioning_touch_performed = False
                state.handwriting_started = False
            self.save_state(state)

            skip_next_m400 = False
            for cmd_i, raw_cmd in enumerate(sec.commands):
                code = raw_cmd.split(";", 1)[0].strip()
                if not code:
                    state.commands_executed_in_section = cmd_i + 1
                    continue
                upper = code.upper()
                if skip_next_m400 and upper == "M400":
                    skip_next_m400 = False
                    state.commands_executed_in_section = cmd_i + 1
                    continue
                skip_next_m400 = False

                if upper.startswith("G28"):
                    self._run_homing_step(
                        cmd_line=code,
                        state=state,
                        machine=machine,
                        transport=transport,
                        book_thickness_mm=sec.book_thickness_mm,
                        z_safe=sec.z_safe_mm,
                        z_up=sec.z_up_mm,
                        next_target_xy=sec.next_start_xy_mm,
                        operation=f"section_{g_idx}_homing",
                    )
                    skip_next_m400 = True
                    state.commands_executed_in_section = cmd_i + 1
                    self.save_state(state)
                    continue

                if upper.startswith("G4 P3000"):
                    state.current_execution_phase = "waiting_3s"
                    self.save_state(state)
                    self._send_verified_command(
                        code,
                        state,
                        machine,
                        transport,
                        operation=f"section_{g_idx}_wait_3s",
                        safe_lift_z=sec.z_safe_mm,
                    )
                    state.wait_3s_completed = True
                    state.current_execution_phase = "post_home_coord_setup"
                    state.commands_executed_in_section = cmd_i + 1
                    self.save_state(state)
                    continue

                # If traveling XY, verify coordinate mode & target coordinate integrity first
                if upper.startswith(("G0 ", "G1 ")) and ("X" in upper or "Y" in upper):
                    if state.units_mode != "G21" or state.positioning_mode != "G90":
                        raise self._halt(
                            state,
                            machine,
                            transport,
                            code="COORDINATE_INTEGRITY_ERROR",
                            operation=f"section_{g_idx}_xy_motion",
                            message="Required G21/G90 coordinate state was not re-established prior to XY motion.",
                            attempt_safe_lift_z=sec.z_safe_mm,
                        )
                    state.coordinate_integrity_verified = True
                    # Entering physical motion for this section: mark in-progress partial until section finishes cleanly
                    if not state.handwriting_started and not state.positioning_touch_performed:
                        state.current_execution_phase = "travel_to_start"
                    state.section_states[g_idx] = "partial_interrupted"
                    if g_idx not in state.interrupted_section_indices:
                        state.interrupted_section_indices.append(g_idx)

                self._send_verified_command(
                    code,
                    state,
                    machine,
                    transport,
                    operation=f"section_{g_idx}_motion",
                    safe_lift_z=sec.z_safe_mm,
                )
                state.commands_executed_in_section = cmd_i + 1

                # Update pen and phase tracking cleanly
                phase_changed = False
                if upper.startswith("G4 P40"):
                    state.positioning_touch_performed = True
                    state.current_execution_phase = "positioning_touch"
                    state.section_states[g_idx] = "partial_interrupted"
                    if g_idx not in state.interrupted_section_indices:
                        state.interrupted_section_indices.append(g_idx)
                    phase_changed = True
                elif "Z" in upper and upper.startswith(("G0 ", "G1 ")):
                    params = {m.group(1): float(m.group(2)) for m in _PARAM_RE.finditer(upper)}
                    if "Z" in params:
                        zv = params["Z"]
                        if zv <= (sec.z_down_mm + sec.z_up_mm) * 0.5:
                            state.pen_state = "pen_down"
                            state.pen_lift_verified = False
                        elif zv >= sec.z_safe_mm - 0.05:
                            state.pen_state = "lifted_safe"
                            state.pen_lift_verified = True
                        else:
                            state.pen_state = "pen_up"
                    phase_changed = True
                elif upper.startswith("G1 ") and ("X" in upper or "Y" in upper) and state.pen_state == "pen_down":
                    if not state.handwriting_started:
                        phase_changed = True
                    state.handwriting_started = True
                    state.current_execution_phase = "handwriting_active"
                    state.section_states[g_idx] = "partial_interrupted"
                    if g_idx not in state.interrupted_section_indices:
                        state.interrupted_section_indices.append(g_idx)

                if phase_changed or (state.commands_executed_in_section % 5 == 0):
                    self.save_state(state)

            # Verify handwriting actually ran before marking section complete
            if not state.handwriting_started and any(
                ln.split(";", 1)[0].strip().upper().startswith("G1 X") for ln in sec.commands
            ):
                raise self._halt(
                    state,
                    machine,
                    transport,
                    code="INCOMPLETE_DOCUMENT",
                    operation=f"section_{g_idx}_verification",
                    message=f"Section {g_idx} finished command stream without starting handwriting.",
                    attempt_safe_lift_z=sec.z_safe_mm,
                )

            sec.status = "completed"
            state.current_execution_phase = "section_finishing"
            state.section_states[g_idx] = "completed"
            state.interrupted_section_indices = [i for i in state.interrupted_section_indices if i != g_idx]
            state.skipped_section_indices = [i for i in state.skipped_section_indices if i != g_idx]
            state.reconciled_partial_sections.pop(g_idx, None)
            if g_idx not in state.completed_section_indices:
                state.completed_section_indices.append(g_idx)
            state.last_completed_global_section_index = g_idx
            self.save_state(state)

        # Final end sequence (safe lift -> safe home if unobstructed)
        last_safe = plan.sections[-1].z_safe_mm if plan.sections else machine.effective_safe_z()
        last_up = plan.sections[-1].z_up_mm if plan.sections else machine.effective_z_pen_up()
        last_book = plan.sections[-1].book_thickness_mm if plan.sections else None
        state.current_execution_phase = "end_sequence"
        self.save_state(state)
        skip_end_m400 = False
        for raw_end in plan.end_commands:
            code = raw_end.split(";", 1)[0].strip()
            if not code:
                continue
            if skip_end_m400 and code.upper() == "M400":
                skip_end_m400 = False
                continue
            skip_end_m400 = False
            if code.upper().startswith("G28"):
                self._run_homing_step(
                    cmd_line=code,
                    state=state,
                    machine=machine,
                    transport=transport,
                    book_thickness_mm=last_book,
                    z_safe=last_safe,
                    z_up=last_up,
                    next_target_xy=None,
                    operation="end_sequence_homing",
                )
                self._send_verified_command("G21", state, machine, transport, operation="end_sequence_units", safe_lift_z=last_safe)
                self._send_verified_command("G90", state, machine, transport, operation="end_sequence_abs", safe_lift_z=last_safe)
                state.coordinate_integrity_verified = (
                    state.units_mode == "G21" and state.positioning_mode == "G90" and state.homing_completed
                )
                skip_end_m400 = True
            else:
                self._send_verified_command(
                    code,
                    state,
                    machine,
                    transport,
                    operation="end_sequence",
                    safe_lift_z=last_safe,
                )

        # Verify ALL sections were explicitly completed or explicitly reconciled
        unreconciled = [
            idx
            for idx in range(plan.section_count)
            if state.section_states.get(idx, "untouched") not in {"completed", "reconciled_skip_to_next"}
        ]
        if unreconciled:
            state.skipped_section_indices = unreconciled
            raise self._halt(
                state,
                machine,
                transport,
                code="INCOMPLETE_DOCUMENT",
                operation="final_completion_check",
                message=f"Cannot mark document completed: unreconciled/skipped sections {unreconciled}.",
            )

        state.completed_section_indices = [
            idx for idx in range(plan.section_count) if state.section_states.get(idx) == "completed"
        ]
        state.skipped_section_indices = [
            idx for idx in range(plan.section_count) if state.section_states.get(idx) != "completed"
        ]
        if state.skipped_section_indices or len(state.completed_section_indices) < plan.section_count:
            state.status = "completed_partial"
            state.current_execution_phase = "completed_partial"
        else:
            state.status = "completed"
            state.current_execution_phase = "completed"
        state.recovery_required = False
        self.save_state(state)
        return state

    def confirm_manual_recovery(
        self,
        state: DocumentExecutionState,
        plan: DocumentExecutionPlan,
        machine: MachineProfile,
        transport: PrinterTransport,
        *,
        inspection_confirmed: bool,
        physical_obstruction_cleared: bool,
        next_position_verified: bool,
        interrupted_section_action: PartialReconciliationAction | None = None,
        interrupted_section_note: str = "",
    ) -> DocumentExecutionState:
        """Require explicit operator verification, partial-section reconciliation, safe lift, and fresh XY homing."""
        if not (inspection_confirmed and physical_obstruction_cleared and next_position_verified):
            raise SafetyRecoveryError(
                "Manual recovery blocked: operator must confirm printer inspection, obstacle clearance, "
                "and next starting position verification."
            )

        for i in range(plan.section_count):
            state.section_states.setdefault(i, "untouched")

        unresolved_partials = state.unresolved_partial_sections()
        if unresolved_partials:
            p_idx = unresolved_partials[0]
            if interrupted_section_action is None:
                raise SafetyRecoveryError(
                    f"Partial interrupted section(s) {unresolved_partials} require explicit reconciliation and "
                    "cannot be silently replayed or skipped. Provide interrupted_section_action="
                    "'finish_manually_skip_to_next' or 'reprint_after_paper_reset' after physical inspection."
                )
            if interrupted_section_action == "finish_manually_skip_to_next":
                state.section_states[p_idx] = "reconciled_skip_to_next"
                state.reconciled_partial_sections[p_idx] = "finish_manually_skip_to_next"
                if interrupted_section_note:
                    state.reconciliation_notes[p_idx] = interrupted_section_note
                state.completed_section_indices = [i for i in state.completed_section_indices if i != p_idx]
                if p_idx not in state.skipped_section_indices:
                    state.skipped_section_indices.append(p_idx)
            elif interrupted_section_action == "reprint_after_paper_reset":
                state.section_states[p_idx] = "reconciled_retry_section"
                state.reconciled_partial_sections[p_idx] = "reprint_after_paper_reset"
                if interrupted_section_note:
                    state.reconciliation_notes[p_idx] = interrupted_section_note
                state.completed_section_indices = [i for i in state.completed_section_indices if i != p_idx]
            else:
                raise SafetyRecoveryError(f"Unsupported reconciliation action: {interrupted_section_action!r}")

        next_idx = self._resolve_resume_start_index(state, plan)
        if next_idx < len(plan.sections):
            target_sec = plan.sections[next_idx]
            z_safe = target_sec.z_safe_mm
            z_up = target_sec.z_up_mm
            book_mm = target_sec.book_thickness_mm
            next_xy = target_sec.next_start_xy_mm
        else:
            last_sec = plan.sections[-1]
            z_safe = last_sec.z_safe_mm
            z_up = last_sec.z_up_mm
            book_mm = last_sec.book_thickness_mm
            next_xy = None

        assess = evaluate_homing_safety(
            machine,
            book_thickness_mm=book_mm,
            z_lift_mm=z_safe,
            current_xy=state.current_xy_mm,
            next_target_xy=next_xy,
        )
        if not assess.is_safe:
            raise SafetyRecoveryError(
                f"Recovery blocked — homing still unsafe ({assess.reason_code}): {'; '.join(assess.block_reasons)}"
            )

        self._verify_safe_pen_lift(
            state,
            machine,
            transport,
            z_safe=z_safe,
            min_required_up_z=z_up,
            operation="recovery_pen_lift",
        )
        self._verify_post_homing(
            state,
            machine,
            transport,
            z_safe=z_safe,
            min_safe_z=z_up,
            operation="recovery_rehome",
        )
        self._send_verified_command("G21", state, machine, transport, operation="recovery_units", safe_lift_z=z_safe)
        self._send_verified_command("G90", state, machine, transport, operation="recovery_abs", safe_lift_z=z_safe)

        state.inspection_confirmed = True
        state.physical_obstruction_cleared = True
        state.rehoming_verified = True
        state.next_position_verified = True
        state.coordinate_integrity_verified = True
        state.recovery_required = False
        state.failure_code = ""
        state.failure_message = ""
        state.failed_operation = ""

        if next_idx >= len(plan.sections) and state.skipped_section_indices:
            state.status = "completed_partial"
            state.current_execution_phase = "completed_partial"

        self.save_state(state)
        return state
