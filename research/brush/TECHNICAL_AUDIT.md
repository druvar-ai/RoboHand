# Technical Audit — Brown University `decoupled-style-descriptors` & BRUSH

- **Repository:** `https://github.com/brownvc/decoupled-style-descriptors`
- **Local isolated clone:** `research/brush/decoupled-style-descriptors/`
- **Inspected commit:** `362e774` (`BRUSH: non-commercial use (drop "research")`)
- **Paper:** Kotani, Tellex, Tompkin — *"Generating Handwriting via Decoupled Style Descriptors"*, ECCV 2020.

## 1. Architecture Summary

1. **Handwriting representation (`DataLoader.py`, `README.md`):**
   - Each raw BRUSH pickle file stores `[sentence, drawing, label]`:
     - `sentence`: string of length `M`
     - `drawing`: `np.ndarray` of shape `(N, 3)` containing `(x, y, eos)` (`eos == 1` marks end of stroke)
     - `label`: `np.ndarray` of shape `(N, M)` one-hot matrix mapping each trajectory point to its character index
   - Original drawings are sampled at 10 ms (0.01 s) in a `120 × 748 px` box (baseline at `y=100`).
   - `_resample20` and `_resample25` variants rescale 5× and sacrifice temporal information for uniform spatial spacing.
   - No explicit pen pressure channel is stored.
2. **Style/Content decoupling (`SynthesisNetwork.py`):**
   - Encodes style via a 3-layer LSTM (`inf_state_lstm`) over strokes.
   - Encodes character content via `char_vec_fc_1` + `char_lstm_1` + `char_vec_fc2_1` producing `256 × 256` invertible matrices per character (`torch.inverse(char_matrix_1)`).
   - Factors writer style as `W = C⁻¹ W_c` and enforces writer consistency across samples (`sentence_Ws_consistency_loss`).
3. **Trajectory generation & MDN:**
   - 2-layer/3-layer generator LSTM feeds a linear head outputting `num_mixtures * 6 + 1` parameters for a 20-component bivariate Mixture Density Network `(π, μx, μy, σx, σy, ρ)` plus `eos` logit.
   - **Pretrained checkpoint status:** README explicitly marks the official Google Drive checkpoint `[2025-12-22 Not currently available.]`.
4. **Why we do NOT replace HandWrite Studio's synthesizer with `SynthesisNetwork`:**
   - `SynthesisNetwork` generates **entire new character shapes** in BRUSH cursive styles, violating our core requirement to preserve HandWrite Studio's existing handwriting appearance.
   - Brown's source license prohibits incorporation into commercial products/services.
   - We therefore keep `decoupled-style-descriptors/` completely isolated and build our own clean-room connector (`research/brush/continuity_model/`) that preserves HandWrite Studio's exact glyph geometry (`0.000 mm` distortion) and learns/generates only smooth intra-word bridges.

## 2. Dependencies & Compatibility

`requirements.txt` pins legacy 2022 packages tested on Python 3.8.5 / 3.9.12:
- `torch==1.11.0`, `numpy==1.22.3`, `scipy==1.8.0`, `Pillow==9.1.0`, `protobuf==3.20.0`, `tensorboardX==2.5`, `gradio`, `svgwrite`, `ffmpeg-python`.
- **DO NOT** install these into HandWrite Studio's main `.venv` (Python 3.12, PyTorch 2.15.0+cpu, PySide6 6.12.1). Use an isolated `research/brush/.venv`.

## 3. Licensing Compliance

- **Source code (`LICENSE`):** Brown Computer Science Department Copyright Notice (2022) — permission granted *for any purpose other than incorporation into a commercial product or service*. Do **not** copy Brown's source files into HandWrite Studio's production source.
- **BRUSH dataset (`LICENSE`, `README.md`):** Non-commercial use **only**. Any model trained on BRUSH (in whole or in part) must remain non-commercial (e.g., CC BY-NC 4.0) and may **not** be released under MIT, Apache 2.0, BSD, or CC BY.
- **Commercial distribution:** Not cleared. Written permission from Prof. James Tompkin is required prior to any commercial use.

## 4. What Is Reusable vs. Clean-Room

| Component | Decision | Reason |
|---|---|---|
| BRUSH dataset (`[sentence, drawing, label]`) | **Research input (non-commercial)** | Valid source of character-to-character transition geometry (`exit`, `entry`, `eos`). |
| `SynthesisNetwork.py` / `DataLoader.py` | **Do NOT copy into app** | Replaces character appearance; restrictive license; pretrained checkpoint unavailable. |
| `research/brush/continuity_model/` | **Clean-room prototype** | Preserves HandWrite Studio glyphs 100%; smooth Hermite baseline + optional BRUSH-trained residual MLP. |
