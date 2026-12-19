"""Configuration switches for all three paper modifications."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

CondenserMode = Literal["full_history", "upstream_summary", "sliding_mask", "batched_mask"]
RecoveryMode = Literal["blind_retry", "receipt_only", "receipt_and_verify"]


@dataclass
class MaskingConfig:
    """Controls Paper 1 (arXiv:2508.21433) and Paper 2 (arXiv:2612.11419)."""

    recent_window: int = 3
    keep_first: int = 2
    min_mask_chars: int = 300
    batch_k: int = 4
    char_threshold: int = 12000
    summary_max_size: int = 12
    enable_retrieve_tool: bool = True


@dataclass
class RecoveryConfig:
    """Controls Paper 3 (arXiv:2611.23353 & arXiv:2612.02524)."""

    mode: RecoveryMode = "receipt_and_verify"
    ledger_path: str | None = None


@dataclass
class HarnessConfig:
    """Top-level toggle configuration for a SafeCoder-Harness run."""

    condenser_mode: CondenserMode = "batched_mask"
    masking: MaskingConfig = field(default_factory=MaskingConfig)
    recovery: RecoveryConfig = field(default_factory=RecoveryConfig)
    max_iterations: int = 18
    model: str = "openai/hy4-flash"
    max_output_tokens: int = 4096
