"""Paired statistical inference engine (sign-flip permutation, Holm, bootstrap CI)."""

from .analysis import (
    HarnessSummary,
    PairwiseComparison,
    StudySummary,
    analyze_study,
    load_cells_csv,
    write_cells_csv,
)
from .inference import (
    PairedTestResult,
    bootstrap_mean_ci,
    holm_bonferroni,
    minimum_detectable_effect,
    paired_sign_flip_permutation,
)

__all__ = [
    "HarnessSummary",
    "PairedTestResult",
    "PairwiseComparison",
    "StudySummary",
    "analyze_study",
    "bootstrap_mean_ci",
    "holm_bonferroni",
    "load_cells_csv",
    "minimum_detectable_effect",
    "paired_sign_flip_permutation",
    "write_cells_csv",
]
