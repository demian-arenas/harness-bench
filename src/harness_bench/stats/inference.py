"""Paired nonparametric statistical inference primitives."""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict
from scipy import stats as scipy_stats


class PairedTestResult(BaseModel):
    """Result of a paired task-blocked hypothesis test, bootstrap CI, and Student-t CIs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    n_tasks: int
    mean_diff: float
    ci_low: float
    ci_high: float
    t_ci_low: float | None = None
    t_ci_high: float | None = None
    bonferroni_ci_low: float | None = None
    bonferroni_ci_high: float | None = None
    p_value: float
    p_holm: float | None = None
    exact: bool


def paired_sign_flip_permutation(
    diffs: Sequence[float],
    *,
    n_resamples: int = 20_000,
    seed: int = 20261115,
    exact_threshold: int = 16,
) -> tuple[float, bool]:
    """Two-sided paired sign-flip permutation test on per-task differences.

    Uses exact enumeration over all 2^n sign flips when n <= exact_threshold,
    and deterministic vectorized Monte Carlo with Phipson-Smyth (c+1)/(B+1)
    correction otherwise.
    """
    arr = np.asarray(diffs, dtype=np.float64)
    n = int(arr.size)
    if n == 0:
        raise ValueError("diffs must be non-empty")

    obs = float(np.abs(np.mean(arr)))
    if obs == 0.0 and bool(np.all(arr == 0.0)):
        return 1.0, True

    tol = 1e-12 * max(1.0, obs)
    if n <= exact_threshold:
        indices = np.arange(1 << n, dtype=np.uint32)
        bits = ((indices[:, None] >> np.arange(n, dtype=np.uint32)) & 1).astype(np.float64)
        signs = 2.0 * bits - 1.0
        means = np.abs(signs @ arr) / float(n)
        extreme = int(np.sum(means >= obs - tol))
        return float(extreme / (1 << n)), True

    rng = np.random.default_rng(seed)
    signs = rng.choice(np.array([-1.0, 1.0], dtype=np.float64), size=(n_resamples, n))
    means = np.abs(signs @ arr) / float(n)
    extreme = int(np.sum(means >= obs - tol))
    return float((extreme + 1) / (n_resamples + 1)), False


def holm_bonferroni(p_values: Sequence[float]) -> list[float]:
    """Step-down Holm-Bonferroni adjusted p-values preserving input order."""
    m = len(p_values)
    if m == 0:
        return []
    for p in p_values:
        if not (0.0 <= p <= 1.0):
            raise ValueError(f"p-value out of [0, 1]: {p}")

    order = sorted(range(m), key=lambda idx: p_values[idx])
    adjusted = [0.0] * m
    running_max = 0.0
    for rank, idx in enumerate(order):
        candidate = (m - rank) * p_values[idx]
        running_max = max(running_max, candidate)
        adjusted[idx] = min(1.0, running_max)
    return adjusted


def bootstrap_mean_ci(
    values: Sequence[float],
    *,
    confidence: float = 0.95,
    n_resamples: int = 10_000,
    seed: int = 20261115,
) -> tuple[float, float]:
    """Deterministic task-level percentile bootstrap CI for the sample mean."""
    arr = np.asarray(values, dtype=np.float64)
    n = int(arr.size)
    if n == 0:
        raise ValueError("values must be non-empty")
    if not (0.0 < confidence < 1.0):
        raise ValueError("confidence must lie strictly in (0, 1)")

    rng = np.random.default_rng(seed)
    sample_indices = rng.integers(0, n, size=(n_resamples, n))
    boot_means = arr[sample_indices].mean(axis=1)
    alpha = 1.0 - confidence
    low, high = np.quantile(boot_means, [alpha / 2.0, 1.0 - alpha / 2.0])
    return float(low), float(high)


def paired_student_t_ci(
    values: Sequence[float],
    *,
    confidence: float = 0.95,
    n_comparisons: int = 1,
) -> tuple[float, float]:
    """Two-sided paired Student-t CI (with optional Bonferroni family adjustment)."""
    arr = np.asarray(values, dtype=np.float64)
    n = int(arr.size)
    if n == 0:
        raise ValueError("values must be non-empty")
    if not (0.0 < confidence < 1.0):
        raise ValueError("confidence must lie strictly in (0, 1)")
    if n_comparisons < 1:
        raise ValueError("n_comparisons must be >= 1")

    mean = float(np.mean(arr))
    if n == 1:
        return mean, mean
    sd = float(np.std(arr, ddof=1))
    alpha = (1.0 - confidence) / float(n_comparisons)
    t_crit = float(scipy_stats.t.ppf(1.0 - alpha / 2.0, df=n - 1))
    half = t_crit * sd / math.sqrt(n)
    return mean - half, mean + half


def minimum_detectable_effect(
    *,
    paired_std: float,
    n_tasks: int,
    alpha: float = 0.05,
    power: float = 0.80,
    n_comparisons: int = 1,
) -> float:
    """Paired Minimum Detectable Effect (MDE) using Student-t critical values (df = n_tasks - 1)."""
    if n_tasks <= 1:
        raise ValueError("n_tasks must be > 1 for paired t-based MDE")
    if paired_std < 0.0:
        raise ValueError("paired_std must be >= 0")
    if n_comparisons < 1:
        raise ValueError("n_comparisons must be >= 1")
    if not (0.0 < alpha < 1.0) or not (0.0 < power < 1.0):
        raise ValueError("alpha and power must lie in (0, 1)")

    df = n_tasks - 1
    t_alpha = float(scipy_stats.t.ppf(1.0 - alpha / (2.0 * n_comparisons), df=df))
    t_power = float(scipy_stats.t.ppf(power, df=df))
    return (t_alpha + t_power) * paired_std / math.sqrt(n_tasks)
