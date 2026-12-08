"""Shared pytest fixtures for HandWrite Studio unit, integration, and regression tests."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from app.config import AppConfig
from app.container import ServiceContainer
from core.printer.machine_profile import MachineProfile


@pytest.fixture()
def temp_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return ws


@pytest.fixture()
def container(temp_workspace: Path) -> ServiceContainer:
    cfg = AppConfig(workspace_root=temp_workspace, random_seed=123)
    svc = ServiceContainer(cfg)
    yield svc
    svc.shutdown()


@pytest.fixture()
def default_machine() -> MachineProfile:
    return MachineProfile(name="Kobra 2 Neo Test")


@pytest.fixture()
def sample_image_with_red_ink(tmp_path: Path) -> Path:
    """Create a synthetic handwriting sample with black ink, blue ink, and red annotations/ticks/crosses."""
    img = np.full((360, 640, 3), 248, dtype=np.uint8)

    # Ruled horizontal lines
    for y in (120, 220):
        cv2.line(img, (20, y), (620, y), (145, 145, 145), 2)

    # Original black handwriting strokes across two lines
    cv2.putText(img, "hello world", (45, 112), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.5, (22, 22, 24), 3, cv2.LINE_AA)
    # Blue ink word on second line
    cv2.putText(img, "test note", (55, 212), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.4, (165, 65, 20), 3, cv2.LINE_AA)

    # Red tick mark (BGR: low B, low G, high R)
    cv2.line(img, (460, 95), (480, 118), (25, 25, 220), 4)
    cv2.line(img, (480, 118), (525, 60), (25, 25, 220), 4)

    # Red cross mark overlapping slightly with black text
    cv2.line(img, (150, 75), (205, 125), (30, 30, 230), 4)
    cv2.line(img, (205, 75), (150, 125), (30, 30, 230), 4)

    # Faded red signature/annotation at bottom
    cv2.ellipse(img, (430, 275), (70, 22), -10, 0, 270, (125, 125, 215), 3)
    cv2.line(img, (370, 295), (520, 285), (130, 130, 210), 2)

    out_path = tmp_path / "sample_with_red.png"
    cv2.imwrite(str(out_path), img)
    return out_path
