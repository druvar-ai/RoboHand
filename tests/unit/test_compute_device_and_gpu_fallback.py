"""Unit & regression tests for crash-safe CUDA/CPU detection, batched ML fallback, and UI status display."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import torch

from app.container import ServiceContainer
from core.compute.device import ComputeDeviceInfo, detect_compute_device
from core.geometry.strokes import Point2D, VectorStroke
from core.handwriting.features import HandwritingFeatures
from ml.datasets.stroke_dataset import resample_stroke_fixed
from ml.inference.pipeline import HandwritingMLInferencePipeline
from ml.models.style_encoder import StyleConditionedTrajectoryNet
from ml.training.adapter import features_to_style_tensor
from ui.windows.main_window import MainWindow


@pytest.mark.unit
def test_detect_compute_device_cpu_when_cuda_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr("core.compute.device._probe_nvidia_smi", lambda: "NVIDIA GeForce RTX 4060 Laptop GPU")
    info = detect_compute_device(force_refresh=True)
    assert info.device == "cpu"
    assert info.is_cuda_active is False
    assert info.nvidia_gpu_detected is True
    assert info.nvidia_gpu_name == "NVIDIA GeForce RTX 4060 Laptop GPU"
    assert "Device: CPU" in info.status_label


@pytest.mark.unit
def test_detect_compute_device_fallback_when_cuda_init_fails(monkeypatch) -> None:
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(
        "core.compute.device.verify_cuda_runtime",
        lambda: (False, "CUDA initialization failed: driver mismatch"),
    )
    monkeypatch.setattr("core.compute.device._probe_nvidia_smi", lambda: "NVIDIA GeForce RTX 4060")
    info = detect_compute_device(force_refresh=True)
    assert info.device == "cpu"
    assert info.cuda_available is True
    assert info.cuda_verified is False
    assert info.is_cuda_active is False
    assert "Falling back to CPU" in info.reason


@pytest.mark.unit
def test_detect_compute_device_activates_cuda_when_verified(monkeypatch) -> None:
    class _Props:
        total_memory = 8188 * 1024 * 1024

    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(
        "core.compute.device.verify_cuda_runtime",
        lambda: (True, "CUDA runtime verified with test tensor operation."),
    )
    monkeypatch.setattr(torch.cuda, "get_device_name", lambda _idx=0: "NVIDIA GeForce RTX 4060")
    monkeypatch.setattr(torch.cuda, "get_device_properties", lambda _idx=0: _Props())

    info = detect_compute_device(force_refresh=True)
    assert info.device == "cuda"
    assert info.is_cuda_active is True
    assert info.vram_total_mb == 8188
    assert info.status_label == "Device: CUDA (NVIDIA GeForce RTX 4060)"


@pytest.mark.unit
def test_detect_compute_device_never_crashes_on_exception(monkeypatch) -> None:
    def _boom():
        raise RuntimeError("broken CUDA loader")

    monkeypatch.setattr(torch.cuda, "is_available", _boom)
    info = detect_compute_device(force_refresh=True)
    assert info.device == "cpu"
    assert info.is_cuda_active is False
    assert "broken CUDA loader" in info.reason


@pytest.mark.unit
def test_batched_ml_pipeline_matches_per_stroke_baseline_and_handles_large_batch(tmp_path: Path) -> None:
    torch.manual_seed(42)
    model = StyleConditionedTrajectoryNet()
    model.eval()

    pipe = HandwritingMLInferencePipeline(tmp_path, device="cpu")
    pipe._model = model
    pipe._device = torch.device("cpu")

    features = HandwritingFeatures(overall_confidence=0.9)
    strokes = [
        VectorStroke(
            points=[
                Point2D(x=float(i * 0.5 + k * 0.15), y=float(np.sin(k * 0.4 + i) * 2.0))
                for k in range(18)
            ]
        )
        for i in range(320)  # Multi-batch (> 256)
    ]

    batched_res = pipe.refine_strokes(strokes, features, enabled=True, batch_size=64)
    assert batched_res.used_neural_model is True
    assert len(batched_res.strokes) == len(strokes)

    # Compare numerically against single-stroke CPU baseline across sampled indices
    style_t = features_to_style_tensor(features)
    with torch.inference_mode():
        for idx in (0, 17, 63, 64, 255, 319):
            orig = strokes[idx]
            inp = torch.from_numpy(resample_stroke_fixed(orig, num_points=32)).unsqueeze(0)
            res, _conf = model(inp, style_t)
            out_arr = (inp + res).squeeze(0).numpy()
            t_src = np.linspace(0.0, 1.0, 32)
            t_dst = np.linspace(0.0, 1.0, len(orig.points))
            nx = np.interp(t_dst, t_src, out_arr[:, 0])
            ny = np.interp(t_dst, t_src, out_arr[:, 1])
            got = batched_res.strokes[idx].points
            assert len(got) == len(orig.points)
            for p_got, ex, ey in zip(got, nx, ny):
                assert p_got.x == pytest.approx(float(ex), abs=1e-5)
                assert p_got.y == pytest.approx(float(ey), abs=1e-5)


@pytest.mark.unit
def test_main_window_statusbar_displays_compute_device(qtbot, container: ServiceContainer) -> None:
    win = MainWindow(container)
    qtbot.addWidget(win)
    assert isinstance(container.compute_device, ComputeDeviceInfo)
    assert container.compute_device.status_label in win._context_lbl.text()
