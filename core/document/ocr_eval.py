"""CER/WER evaluation metrics and visual OCR debugging artifact manager.

No ground-truth text or scores are ever fabricated: samples without verified
ground truth are explicitly reported as ``unscored``.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

import cv2
import numpy as np
from PIL import Image


def _levenshtein(seq_a: Sequence[Any], seq_b: Sequence[Any]) -> int:
    if not seq_a:
        return len(seq_b)
    if not seq_b:
        return len(seq_a)
    prev = list(range(len(seq_b) + 1))
    for i, a in enumerate(seq_a, start=1):
        curr = [i] + [0] * len(seq_b)
        for j, b in enumerate(seq_b, start=1):
            cost = 0 if a == b else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[-1]


def compute_cer(reference: str, hypothesis: str) -> float:
    """Compute Character Error Rate (edit_distance / max(1, len(reference)))."""
    ref = list(reference)
    hyp = list(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return float(_levenshtein(ref, hyp)) / float(len(ref))


def compute_wer(reference: str, hypothesis: str) -> float:
    """Compute Word Error Rate (word edit_distance / max(1, len(ref_words)))."""
    ref = reference.split()
    hyp = hypothesis.split()
    if not ref:
        return 0.0 if not hyp else 1.0
    return float(_levenshtein(ref, hyp)) / float(len(ref))


@dataclass
class EvaluationSampleResult:
    """Per-sample evaluation outcome comparing recognition output against verified ground truth."""

    sample_id: str
    category: str
    source_path: str
    pipeline_name: str
    ground_truth: str | None
    recognized_text: str
    raw_model_text: str
    cer: float | None
    wer: float | None
    processing_time_ms: float
    line_count: int
    scored: bool
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_sample(
    *,
    sample_id: str,
    category: str,
    source_path: str,
    pipeline_name: str,
    ground_truth: str | None,
    recognized_text: str,
    raw_model_text: str,
    processing_time_ms: float,
    line_count: int,
    notes: str = "",
) -> EvaluationSampleResult:
    """Score one sample if and only if verified ground truth is provided."""
    if ground_truth is None or not ground_truth.strip():
        return EvaluationSampleResult(
            sample_id=sample_id,
            category=category,
            source_path=source_path,
            pipeline_name=pipeline_name,
            ground_truth=ground_truth,
            recognized_text=recognized_text,
            raw_model_text=raw_model_text,
            cer=None,
            wer=None,
            processing_time_ms=round(float(processing_time_ms), 2),
            line_count=int(line_count),
            scored=False,
            notes=notes or "unscored (no verified ground truth)",
        )
    ref_norm = "\n".join(ln.strip() for ln in ground_truth.strip().splitlines() if ln.strip())
    hyp_norm = "\n".join(ln.strip() for ln in recognized_text.strip().splitlines() if ln.strip())
    return EvaluationSampleResult(
        sample_id=sample_id,
        category=category,
        source_path=source_path,
        pipeline_name=pipeline_name,
        ground_truth=ground_truth,
        recognized_text=recognized_text,
        raw_model_text=raw_model_text,
        cer=round(compute_cer(ref_norm, hyp_norm), 4),
        wer=round(compute_wer(ref_norm, hyp_norm), 4),
        processing_time_ms=round(float(processing_time_ms), 2),
        line_count=int(line_count),
        scored=True,
        notes=notes,
    )


def summarize_evaluation(results: Sequence[EvaluationSampleResult]) -> dict[str, Any]:
    """Aggregate CER/WER per category and pipeline without mixing unscored samples."""
    by_pipeline: dict[str, list[EvaluationSampleResult]] = {}
    for r in results:
        by_pipeline.setdefault(r.pipeline_name, []).append(r)

    summary: dict[str, Any] = {}
    for pipe, items in by_pipeline.items():
        scored = [i for i in items if i.scored and i.cer is not None and i.wer is not None]
        cats: dict[str, dict[str, Any]] = {}
        for item in scored:
            c = cats.setdefault(item.category, {"count": 0, "cer_sum": 0.0, "wer_sum": 0.0, "ms_sum": 0.0})
            c["count"] += 1
            c["cer_sum"] += float(item.cer or 0.0)
            c["wer_sum"] += float(item.wer or 0.0)
            c["ms_sum"] += float(item.processing_time_ms)
        cat_avgs = {
            k: {
                "count": v["count"],
                "avg_cer": round(v["cer_sum"] / v["count"], 4),
                "avg_wer": round(v["wer_sum"] / v["count"], 4),
                "avg_ms": round(v["ms_sum"] / v["count"], 2),
            }
            for k, v in cats.items()
        }
        summary[pipe] = {
            "total_samples": len(items),
            "scored_samples": len(scored),
            "unscored_samples": len(items) - len(scored),
            "avg_cer": round(sum(float(i.cer or 0.0) for i in scored) / len(scored), 4) if scored else None,
            "avg_wer": round(sum(float(i.wer or 0.0) for i in scored) / len(scored), 4) if scored else None,
            "avg_ms": round(sum(i.processing_time_ms for i in items) / len(items), 2) if items else 0.0,
            "by_category": cat_avgs,
        }
    return summary


@dataclass
class OCRDebugArtifacts:
    """Paths to all intermediate visual & JSON debugging artifacts saved for one page."""

    page_dir: str
    original_path: str | None = None
    deskewed_path: str | None = None
    ruled_mask_path: str | None = None
    cleaned_path: str | None = None
    regions_overlay_path: str | None = None
    raw_crop_paths: list[str] = field(default_factory=list)
    model_input_paths: list[str] = field(default_factory=list)
    report_json_path: str | None = None


def create_controlled_debug_dir(prefix: str = "hws_ocr_debug_") -> Path:
    """Create a controlled temporary directory for optional visual OCR debugging."""
    return Path(tempfile.mkdtemp(prefix=prefix))


def cleanup_debug_dir(debug_dir: str | Path | None) -> None:
    """Safely remove a temporary OCR debug directory."""
    if not debug_dir:
        return
    p = Path(debug_dir)
    if p.exists() and p.is_dir():
        shutil.rmtree(p, ignore_errors=True)


def render_regions_overlay(
    image_bgr: np.ndarray,
    bboxes: Sequence[tuple[int, int, int, int]],
) -> np.ndarray:
    """Draw numbered bounding boxes showing detected handwriting line regions & reading order."""
    overlay = image_bgr.copy() if image_bgr.ndim == 3 else cv2.cvtColor(image_bgr, cv2.COLOR_GRAY2BGR)
    palette = [
        (0, 140, 255),
        (40, 180, 60),
        (220, 80, 40),
        (180, 60, 200),
        (20, 160, 180),
    ]
    for idx, (x0, y0, x1, y1) in enumerate(bboxes):
        col = palette[idx % len(palette)]
        cv2.rectangle(overlay, (int(x0), int(y0)), (int(x1), int(y1)), col, 2)
        label = f"#{idx + 1}"
        ty = max(16, int(y0) - 4)
        cv2.putText(overlay, label, (int(x0) + 2, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.55, col, 2, cv2.LINE_AA)
    return overlay


def _save_pil_rgb(img: Image.Image, path: Path) -> str:
    img.convert("RGB").save(str(path))
    return str(path)


def save_page_debug_artifacts(
    debug_root: str | Path,
    page_number: int,
    *,
    original_bgr: np.ndarray,
    prepared_bgr: np.ndarray,
    ruled_line_mask: np.ndarray | None,
    cleaned_bgr: np.ndarray | None,
    bboxes: Sequence[tuple[int, int, int, int]],
    raw_crops: Sequence[Image.Image] = (),
    model_inputs: Sequence[Image.Image] = (),
    metadata: dict[str, Any] | None = None,
) -> OCRDebugArtifacts:
    """Persist all inspectable intermediate stages for one page under ``debug_root/page_XXX``."""
    page_dir = Path(debug_root) / f"page_{page_number:03d}"
    crops_dir = page_dir / "line_crops"
    inputs_dir = page_dir / "model_inputs"
    crops_dir.mkdir(parents=True, exist_ok=True)
    inputs_dir.mkdir(parents=True, exist_ok=True)

    art = OCRDebugArtifacts(page_dir=str(page_dir))

    p_orig = page_dir / "01_original.png"
    cv2.imwrite(str(p_orig), original_bgr)
    art.original_path = str(p_orig)

    p_desk = page_dir / "02_deskewed.png"
    cv2.imwrite(str(p_desk), prepared_bgr)
    art.deskewed_path = str(p_desk)

    if ruled_line_mask is not None:
        p_mask = page_dir / "03_ruled_line_mask.png"
        cv2.imwrite(str(p_mask), ruled_line_mask)
        art.ruled_mask_path = str(p_mask)

    eff_clean = cleaned_bgr if cleaned_bgr is not None else prepared_bgr
    p_clean = page_dir / "04_cleaned.png"
    cv2.imwrite(str(p_clean), eff_clean)
    art.cleaned_path = str(p_clean)

    overlay = render_regions_overlay(eff_clean, bboxes)
    p_ov = page_dir / "05_text_regions_overlay.png"
    cv2.imwrite(str(p_ov), overlay)
    art.regions_overlay_path = str(p_ov)

    for i, img in enumerate(raw_crops, start=1):
        art.raw_crop_paths.append(_save_pil_rgb(img, crops_dir / f"line_{i:02d}_raw_crop.png"))

    for i, img in enumerate(model_inputs, start=1):
        art.model_input_paths.append(_save_pil_rgb(img, inputs_dir / f"line_{i:02d}_model_input.png"))

    p_json = page_dir / "08_debug_report.json"
    p_json.write_text(json.dumps(metadata or {}, indent=2, ensure_ascii=False), encoding="utf-8")
    art.report_json_path = str(p_json)
    return art
