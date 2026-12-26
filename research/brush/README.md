# HandWrite Studio — BRUSH Continuity Research Module

> **Non-Commercial Research Notice:** The cloned repository (`decoupled-style-descriptors/`) and the BRUSH dataset are restricted to **non-commercial use only**. Any model weights trained in whole or in part on BRUSH must be distributed under non-commercial terms (e.g., CC BY-NC 4.0). Do **not** copy Brown's source files into HandWrite Studio's production packages.

## Directory Layout

- `decoupled-style-descriptors/` — isolated upstream clone (`commit 362e774`) for read-only reference.
- `inspect_dataset.py` — validates and reports statistics on downloaded BRUSH pickle samples.
- `continuity_model/` — clean-room, isolated continuity-learning prototype:
  - `model.py` — exact-endpoint cubic Hermite baseline + optional `ContinuityConnectorNet` residual MLP.
  - `dataset.py` — extracts consecutive within-word character transition pairs from `[sentence, drawing, label]` pickles.
  - `adapter.py` — disabled-by-default integration adapter preserving HandWrite Studio's word-level pen-down invariant.
- `TECHNICAL_AUDIT.md` — full architecture, dependency, and license audit.

## Dataset Setup (Manual Browser Download)

The official BRUSH dataset ZIP (`566.6 MB`) is hosted on Google Drive (which displays an interactive confirmation page for large files):

1. Download from: `https://drive.google.com/file/d/1NIIXDfmpUhI6i80Dg2363PIdllY7FRVQ/view?usp=sharing`
2. Extract to: `research/brush/data/BRUSH/` (so writer folders sit at `research/brush/data/BRUSH/{writer_id}/{drawing_id}`).
3. Inspect & validate:
   ```powershell
   .\.venv\Scripts\python.exe research\brush\inspect_dataset.py --data-dir research\brush\data\BRUSH
   ```

## Isolated Research Environment

Never install `decoupled-style-descriptors/requirements.txt` into HandWrite Studio's main `.venv`. Use `uv` to create an isolated environment:

```powershell
uv venv research\brush\.venv --python 3.9
uv pip install --python research\brush\.venv\Scripts\python.exe -r research\brush\decoupled-style-descriptors\requirements.txt
```

## Integration Architecture (Preserving Existing Handwriting)

```text
HandWrite Studio Synthesizer (glyph shapes + word_id)
  -> Source-word identity preserved across transforms & multi-pass
  -> Optional Continuity Adapter (research/brush/continuity_model/adapter.py, OFF by default)
  -> GCodeGenerator (enforces 1 pen-down / 1 pen-up per complete source word)
```

## Known Limitations

- Pretrained upstream checkpoint is marked `[2025-12-22 Not currently available.]` by the authors.
- BRUSH dataset is not yet downloaded locally (requires browser confirmation on Google Drive).
- Model weights are not yet trained; the adapter falls back cleanly to exact deterministic connectors preserving `0.000 mm` glyph distortion.
