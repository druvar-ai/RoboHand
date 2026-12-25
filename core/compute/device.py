"""Automatic, crash-safe NVIDIA CUDA / CPU hardware detection and verification.

Notes:
- Probes PyTorch CUDA availability and runs a tiny test tensor operation to confirm
  GPU runtime libraries actually work before advertising CUDA as active.
- Detects physical NVIDIA GPUs via `nvidia-smi` when PyTorch is a CPU-only build,
  so the user gets an honest status message instead of silent confusion.
- Never raises or blocks application startup on any GPU/driver/subprocess error.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass

logger = logging.getLogger(__name__)

_CACHE_LOCK = threading.Lock()
_CACHED_DEVICE: ComputeDeviceInfo | None = None


@dataclass(frozen=True)
class ComputeDeviceInfo:
    """Verified compute device status used across HandWrite Studio."""

    device: str  # "cuda" or "cpu"
    device_name: str
    cuda_available: bool
    cuda_verified: bool
    nvidia_gpu_detected: bool
    nvidia_gpu_name: str | None
    torch_version: str
    torch_cuda_version: str | None
    vram_total_mb: int | None
    reason: str

    @property
    def is_cuda_active(self) -> bool:
        return self.device == "cuda" and self.cuda_verified

    @property
    def status_label(self) -> str:
        if self.is_cuda_active:
            return f"Device: CUDA ({self.device_name})"
        if self.nvidia_gpu_detected and self.torch_cuda_version is None:
            return "Device: CPU (CUDA torch not installed)"
        return "Device: CPU"


def _probe_nvidia_smi() -> str | None:
    """Return the first NVIDIA GPU name from nvidia-smi if available, else None."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.run(
            [exe, "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=creation_flags,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip().splitlines()[0].strip()
    except Exception:
        return None
    return None


def verify_cuda_runtime() -> tuple[bool, str]:
    """Execute a minimal CUDA tensor operation to confirm GPU libraries actually work."""
    try:
        import torch

        if not torch.cuda.is_available():
            return False, "torch.cuda.is_available() returned False."
        a = torch.tensor([1.0, 2.0, 3.0, 4.0], dtype=torch.float32, device="cuda")
        b = (a * 2.0 + 1.0).sum().item()
        if abs(float(b) - 24.0) > 1e-4:
            return False, f"Unexpected CUDA verification result: {b}"
        torch.cuda.synchronize()
        return True, "CUDA runtime verified with test tensor operation."
    except Exception as exc:
        return False, f"CUDA initialization failed: {exc}"


def detect_compute_device(
    *,
    force_refresh: bool = False,
    prefer_cuda: bool = True,
) -> ComputeDeviceInfo:
    """Detect and verify the best working compute device (CUDA if verified, else CPU)."""
    global _CACHED_DEVICE
    with _CACHE_LOCK:
        if _CACHED_DEVICE is not None and not force_refresh:
            return _CACHED_DEVICE

    torch_version = "unavailable"
    torch_cuda_version: str | None = None
    cuda_available = False
    cuda_verified = False
    device = "cpu"
    device_name = "CPU"
    vram_total_mb: int | None = None
    nvidia_name: str | None = None
    reason = "Running on CPU."

    try:
        import torch

        torch_version = str(torch.__version__)
        torch_cuda_version = getattr(torch.version, "cuda", None)
        if prefer_cuda:
            cuda_available = bool(torch.cuda.is_available())
            if cuda_available:
                ok, v_msg = verify_cuda_runtime()
                cuda_verified = ok
                if ok:
                    device = "cuda"
                    nvidia_name = str(torch.cuda.get_device_name(0))
                    device_name = nvidia_name
                    try:
                        props = torch.cuda.get_device_properties(0)
                        vram_total_mb = int(props.total_memory // (1024 * 1024))
                    except Exception:
                        vram_total_mb = None
                    reason = v_msg
                else:
                    nvidia_name = _probe_nvidia_smi()
                    reason = f"{v_msg} Falling back to CPU."
            else:
                nvidia_name = _probe_nvidia_smi()
                if nvidia_name and torch_cuda_version is None:
                    reason = (
                        f"Detected NVIDIA GPU '{nvidia_name}', but PyTorch {torch_version} "
                        "is a CPU-only build. Using CPU."
                    )
                elif nvidia_name:
                    reason = (
                        f"Detected NVIDIA GPU '{nvidia_name}', but CUDA is unavailable "
                        f"(torch={torch_version}, cuda={torch_cuda_version}). Using CPU."
                    )
                else:
                    reason = "No CUDA-capable NVIDIA GPU detected. Using CPU."
        else:
            reason = "GPU acceleration disabled by configuration. Using CPU."
    except Exception as exc:
        logger.warning("Compute device detection encountered an error; using CPU: %s", exc)
        reason = f"GPU detection error ({exc}); using CPU."

    info = ComputeDeviceInfo(
        device=device,
        device_name=device_name,
        cuda_available=cuda_available,
        cuda_verified=cuda_verified,
        nvidia_gpu_detected=bool(nvidia_name),
        nvidia_gpu_name=nvidia_name,
        torch_version=torch_version,
        torch_cuda_version=torch_cuda_version,
        vram_total_mb=vram_total_mb,
        reason=reason,
    )
    logger.info(
        "Compute device selected: %s (cuda_verified=%s, torch=%s, reason=%s)",
        info.device,
        info.cuda_verified,
        info.torch_version,
        info.reason,
    )
    with _CACHE_LOCK:
        _CACHED_DEVICE = info
    return info
