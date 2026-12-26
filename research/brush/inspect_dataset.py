"""BRUSH Dataset Inspector & Trajectory Visualizer (isolated research script).

Validates the official BRUSH pickle structure:
    [sentence: str, drawing: np.ndarray(N, 3), label: np.ndarray(N, M)]
where drawing columns are (x, y, eos) and label is (N, M) one-hot character assignment.
"""

from __future__ import annotations

import argparse
import json
import pickle
from collections import Counter
from pathlib import Path
from typing import Any


def inspect_brush_dataset(data_dir: Path, *, max_samples: int | None = None) -> dict[str, Any]:
    if not data_dir.exists():
        return {
            "status": "missing_dataset",
            "data_dir": str(data_dir),
            "message": (
                "BRUSH dataset directory not found. Download the 566.6 MB ZIP from "
                "https://drive.google.com/file/d/1NIIXDfmpUhI6i80Dg2363PIdllY7FRVQ/view?usp=sharing "
                "and extract it into research/brush/data/BRUSH/."
            ),
        }

    writer_dirs = sorted(p for p in data_dir.iterdir() if p.is_dir())
    total_samples = 0
    corrupted: list[str] = []
    label_mismatches = 0
    sentences: set[str] = set()
    char_counter: Counter[str] = Counter()
    word_counter: Counter[str] = Counter()
    stroke_counts: list[int] = []
    seq_lengths: list[int] = []
    total_points = 0
    eos_ones = 0
    min_x = float("inf")
    max_x = float("-inf")
    min_y = float("inf")
    max_y = float("-inf")

    for wdir in writer_dirs:
        for fpath in sorted(wdir.iterdir()):
            if not fpath.is_file() or "_resample" in fpath.name:
                continue
            if max_samples is not None and total_samples >= max_samples:
                break
            try:
                with fpath.open("rb") as f:
                    obj = pickle.load(f)
                sentence, drawing, label = obj
                n = len(drawing)
                m = len(sentence)
                if n == 0 or drawing.shape != (n, 3):
                    corrupted.append(f"{fpath}: bad drawing shape {getattr(drawing, 'shape', None)}")
                    continue
                if label.shape != (n, m):
                    label_mismatches += 1
                total_samples += 1
                total_points += n
                seq_lengths.append(n)
                eos_col = drawing[:, 2]
                eos_n = int((eos_col > 0.5).sum())
                eos_ones += eos_n
                stroke_counts.append(max(1, eos_n))
                min_x = min(min_x, float(drawing[:, 0].min()))
                max_x = max(max_x, float(drawing[:, 0].max()))
                min_y = min(min_y, float(drawing[:, 1].min()))
                max_y = max(max_y, float(drawing[:, 1].max()))
                sentences.add(sentence)
                char_counter.update(sentence)
                word_counter.update(w for w in sentence.split() if w)
            except Exception as exc:
                corrupted.append(f"{fpath}: {exc}")

    return {
        "status": "ok",
        "writers": len(writer_dirs),
        "samples": total_samples,
        "unique_sentences": len(sentences),
        "total_points": total_points,
        "eos_frequency": round(eos_ones / max(1, total_points), 4),
        "avg_seq_len": round(sum(seq_lengths) / max(1, len(seq_lengths)), 1),
        "avg_strokes_per_sample": round(sum(stroke_counts) / max(1, len(stroke_counts)), 2),
        "coord_range": {
            "x": [round(min_x, 2), round(max_x, 2)] if total_samples else None,
            "y": [round(min_y, 2), round(max_y, 2)] if total_samples else None,
        },
        "top_chars": char_counter.most_common(20),
        "top_words": word_counter.most_common(20),
        "label_mismatches": label_mismatches,
        "corrupted_count": len(corrupted),
        "corrupted_examples": corrupted[:10],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect and validate the BRUSH dataset.")
    parser.add_argument("--data-dir", type=Path, default=Path("research/brush/data/BRUSH"))
    parser.add_argument("--max-samples", type=int, default=None)
    parser.add_argument("--out-json", type=Path, default=None)
    args = parser.parse_args()
    report = inspect_brush_dataset(args.data_dir, max_samples=args.max_samples)
    text = json.dumps(report, indent=2)
    print(text)
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
