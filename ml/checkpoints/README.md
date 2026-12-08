# Model Checkpoints Directory

This directory stores verified local PyTorch checkpoints (`style_trajectory_v1.pt`
paired with `style_trajectory_v1.meta.json` containing its SHA-256 checksum).

By default, no unverified or synthetic model weights are bundled. When no verified
pretrained checkpoint is present, HandWrite Studio transparently runs its
geometry-based handwriting synthesis and style-adaptation engine, which transforms
extracted user glyph templates and parametric vector strokes using the learned
handwriting profile (slant, aspect ratio, ascender/descender proportions, letter/word
spacing, baseline undulation, and deterministic stroke variation).
