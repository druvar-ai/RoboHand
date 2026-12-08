"""PyTorch style-conditioned stroke trajectory refinement model."""

from __future__ import annotations

import torch
import torch.nn as nn


class StyleConditionedTrajectoryNet(nn.Module):
    """Compact CPU-friendly PyTorch network predicting smooth trajectory style residuals.

    Input:
      - stroke_xy: Tensor of shape (B, N, 2) normalized glyph stroke coordinates
      - style_vec: Tensor of shape (B, 12) standardized HandwritingFeatures vector
    Output:
      - residual_xy: Tensor of shape (B, N, 2) bounded style offset residuals
      - confidence: Tensor of shape (B, 1) estimated refinement confidence in (0, 1)
    """

    def __init__(self, style_dim: int = 12, hidden_dim: int = 64) -> None:
        super().__init__()
        self.style_encoder = nn.Sequential(
            nn.Linear(style_dim, hidden_dim),
            nn.SiLU(),
            nn.Linear(hidden_dim, hidden_dim),
            nn.SiLU(),
        )
        self.point_conv = nn.Sequential(
            nn.Conv1d(2 + hidden_dim, hidden_dim, kernel_size=3, padding=1),
            nn.SiLU(),
            nn.Conv1d(hidden_dim, hidden_dim, kernel_size=3, padding=1),
            nn.SiLU(),
            nn.Conv1d(hidden_dim, 2, kernel_size=1),
        )
        self.confidence_head = nn.Sequential(
            nn.Linear(hidden_dim, 16),
            nn.SiLU(),
            nn.Linear(16, 1),
            nn.Sigmoid(),
        )

    def forward(self, stroke_xy: torch.Tensor, style_vec: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        batch_size, num_pts, _ = stroke_xy.shape
        style_emb = self.style_encoder(style_vec)  # (B, H)
        style_expanded = style_emb.unsqueeze(1).expand(batch_size, num_pts, -1)  # (B, N, H)
        combined = torch.cat([stroke_xy, style_expanded], dim=-1).transpose(1, 2)  # (B, 2+H, N)
        # Bound residual magnitude to keep glyph legibility intact
        residual = torch.tanh(self.point_conv(combined).transpose(1, 2)) * 0.045
        conf = self.confidence_head(style_emb)
        return residual, conf
