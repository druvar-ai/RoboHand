"""Compute device detection and optional CUDA acceleration helpers."""

from core.compute.device import ComputeDeviceInfo, detect_compute_device, verify_cuda_runtime

__all__ = ["ComputeDeviceInfo", "detect_compute_device", "verify_cuda_runtime"]
