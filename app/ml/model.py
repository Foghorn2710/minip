"""Temporal convolutional highlight scorer for Clippng.

Input contract:
- (T, F): one video sequence, returns (T,)
- (B, T, F): batch of video sequences, returns (B, T)
- (N, F): independent frames, returns (N,) for backward-compatible callers

The architecture retains the same 10 input features but adds temporal context.
Old MLP checkpoints are NOT compatible; keep a backup before retraining.
"""
from __future__ import annotations

import torch
import torch.nn as nn

FEATURE_NAMES = [
    "rms_norm",
    "rms_delta",
    "rms_local_contrast",
    "onset_norm",
    "centroid_norm",
    "zcr_norm",
    "motion_norm",
    "face_presence",
    "speech_density",
    "hook_density",
]


class ResidualTemporalBlock(nn.Module):
    def __init__(self, channels: int, dilation: int, dropout: float = 0.15):
        super().__init__()
        self.conv1 = nn.Conv1d(
            channels, channels, kernel_size=3, padding=dilation,
            dilation=dilation
        )
        self.norm1 = nn.BatchNorm1d(channels)
        self.conv2 = nn.Conv1d(
            channels, channels, kernel_size=3, padding=dilation,
            dilation=dilation
        )
        self.norm2 = nn.BatchNorm1d(channels)
        self.dropout = nn.Dropout(dropout)
        self.activation = nn.GELU()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        residual = x
        x = self.dropout(self.activation(self.norm1(self.conv1(x))))
        x = self.norm2(self.conv2(x))
        return self.activation(x + residual)


class MRHiSumHighlightNet(nn.Module):
    """TCN that scores each second using nearby temporal context."""

    def __init__(
        self,
        in_dim: int = len(FEATURE_NAMES),
        hidden_dims: tuple[int, ...] = (64, 64),
    ):
        super().__init__()
        channels = int(hidden_dims[0]) if hidden_dims else 64
        self.input_projection = nn.Conv1d(in_dim, channels, kernel_size=1)
        self.temporal = nn.Sequential(
            ResidualTemporalBlock(channels, dilation=1),
            ResidualTemporalBlock(channels, dilation=2),
            ResidualTemporalBlock(channels, dilation=4),
        )
        self.output_norm = nn.LayerNorm(channels)
        self.head = nn.Sequential(
            nn.Linear(channels, 32),
            nn.GELU(),
            nn.Dropout(0.15),
            nn.Linear(32, 1),
            nn.Sigmoid(),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        squeeze_batch = False
        if x.ndim == 2:
            # Treat (T,F) as a single ordered video sequence.
            x = x.unsqueeze(0)
            squeeze_batch = True
        elif x.ndim != 3:
            raise ValueError(f"Expected (T,F) or (B,T,F), got shape {tuple(x.shape)}")

        # Conv1d expects (B,F,T).
        z = x.transpose(1, 2)
        z = self.input_projection(z)
        z = self.temporal(z)
        z = z.transpose(1, 2)
        z = self.output_norm(z)
        scores = self.head(z).squeeze(-1)
        return scores.squeeze(0) if squeeze_batch else scores
