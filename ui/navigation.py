"""Workflow navigation history manager for HandWrite Studio."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WorkflowStepInfo:
    """Metadata describing a workflow or utility page in the application."""

    key: str
    title: str
    step_number: int | None
    is_workflow: bool = True


WORKFLOW_STEPS: list[WorkflowStepInfo] = [
    WorkflowStepInfo("dashboard", "Dashboard", 1),
    WorkflowStepInfo("profiles", "Handwriting Profile Manager", 2),
    WorkflowStepInfo("sample_analysis", "Sample Upload & Analysis", 3),
    WorkflowStepInfo("red_ink", "Red Ink Removal", 4),
    WorkflowStepInfo("handwritten_extractor", "Handwritten Scan Extractor", None, is_workflow=False),
    WorkflowStepInfo("document_import", "Document Import", 5),
    WorkflowStepInfo("text_editor", "Text Editor", 6),
    WorkflowStepInfo("page_config", "Page & Book Thickness", 7),
    WorkflowStepInfo("handwriting_preview", "Preview & Approve", 8),
    WorkflowStepInfo("diagram_editor", "Diagram Management", 9),
    WorkflowStepInfo("diagram_library", "Diagram Library", None, is_workflow=False),
    WorkflowStepInfo("gcode_generator", "Export G-Code", 10),
    WorkflowStepInfo("gcode_simulator", "G-Code Preview", 11),
    WorkflowStepInfo("print_jobs", "Print Job Manager", 12),
    WorkflowStepInfo("printer_config", "Hardware: Printer Profile", None, is_workflow=False),
    WorkflowStepInfo("calibration", "Hardware: Offset & Pause Verify", None, is_workflow=False),
    WorkflowStepInfo("settings", "Settings", None, is_workflow=False),
    WorkflowStepInfo("logs", "Logs & Diagnostics", None, is_workflow=False),
]

WORKFLOW_STEP_MAP: dict[str, WorkflowStepInfo] = {item.key: item for item in WORKFLOW_STEPS}
TOTAL_WORKFLOW_STEPS = sum(1 for item in WORKFLOW_STEPS if item.is_workflow)


class NavigationManager:
    """Manages chronological Back/Forward/Home page history across HandWrite Studio."""

    def __init__(self, initial_page: str = "dashboard", max_history: int = 100) -> None:
        self._history: list[str] = [initial_page]
        self._index: int = 0
        self._max_history = max(10, int(max_history))

    @property
    def current(self) -> str:
        return self._history[self._index]

    @property
    def history(self) -> list[str]:
        return list(self._history)

    @property
    def index(self) -> int:
        return self._index

    @property
    def can_back(self) -> bool:
        return self._index > 0

    @property
    def can_forward(self) -> bool:
        return self._index < len(self._history) - 1

    def push(self, page_key: str) -> str:
        """Navigate to a new page, truncating any forward branch if active."""
        if page_key == self.current:
            return page_key
        if self._index < len(self._history) - 1:
            self._history = self._history[: self._index + 1]
        self._history.append(page_key)
        if len(self._history) > self._max_history:
            overflow = len(self._history) - self._max_history
            self._history = self._history[overflow:]
        self._index = len(self._history) - 1
        return self.current

    def back(self) -> str | None:
        """Move one step backward in history without altering forward branch."""
        if not self.can_back:
            return None
        self._index -= 1
        return self.current

    def forward(self) -> str | None:
        """Move one step forward in history."""
        if not self.can_forward:
            return None
        self._index += 1
        return self.current

    def home(self) -> str:
        """Navigate to dashboard while recording history so Back returns here."""
        return self.push("dashboard")

    def step_indicator_text(self, page_key: str | None = None) -> str:
        """Return a clean human-readable step indicator for the toolbar."""
        key = page_key or self.current
        info = WORKFLOW_STEP_MAP.get(key)
        if info is None:
            return key
        if info.is_workflow and info.step_number is not None:
            return f"Step {info.step_number} of {TOTAL_WORKFLOW_STEPS}: {info.title}"
        if info.key == "diagram_library":
            return "Section D: Diagram Library"
        return f"Utility: {info.title}"
