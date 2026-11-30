"""Paired statistical inference engine (sign-flip permutation, Holm, bootstrap CI)."""

from .analysis import (
    HarnessSummary,
    PairwiseComparison,
    StratifiedGroupSummary,
    StudySummary,
    analyze_study,
    load_cells_csv,
    load_task_graders,
    write_cells_csv,
)
from .inference import (
    PairedTestResult,
    bootstrap_mean_ci,
    holm_bonferroni,
    minimum_detectable_effect,
    paired_sign_flip_permutation,
    paired_student_t_ci,
)

__all__ = [
    "HarnessSummary",
    "PairedTestResult",
    "PairwiseComparison",
    "StratifiedGroupSummary",
    "StudySummary",
    "analyze_study",
    "bootstrap_mean_ci",
    "holm_bonferroni",
    "load_cells_csv",
    "load_task_graders",
    "minimum_detectable_effect",
    "paired_sign_flip_permutation",
    "paired_student_t_ci",
    "write_cells_csv",
]
