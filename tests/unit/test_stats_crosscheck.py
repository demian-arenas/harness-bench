"""Cross-check custom statistical engine against independent scipy.stats implementations."""

from __future__ import annotations

import numpy as np
from scipy import stats as scipy_stats

from harness_bench.stats import (
    bootstrap_mean_ci,
    holm_bonferroni,
    minimum_detectable_effect,
    paired_sign_flip_permutation,
)


def test_exact_sign_flip_matches_scipy_permutation_test() -> None:
    a = np.array([0.8, 0.6, 0.5, 0.9, 0.4, 0.7, 0.3, 0.85, 0.55, 0.65])
    b = np.array([0.7, 0.5, 0.55, 0.75, 0.35, 0.6, 0.4, 0.7, 0.5, 0.55])
    diffs = a - b

    custom_p, is_exact = paired_sign_flip_permutation(diffs, exact_threshold=16)
    assert is_exact is True

    scipy_res = scipy_stats.permutation_test(
        (a, b),
        statistic=lambda x, y: np.mean(x - y),
        permutation_type="samples",
        alternative="two-sided",
        n_resamples=np.inf,
    )
    assert abs(custom_p - float(scipy_res.pvalue)) < 1e-12


def test_monte_carlo_sign_flip_matches_scipy_within_mc_tolerance() -> None:
    rng = np.random.default_rng(42)
    a = rng.normal(loc=0.52, scale=0.15, size=34)
    b = rng.normal(loc=0.47, scale=0.15, size=34)
    diffs = a - b

    custom_p, is_exact = paired_sign_flip_permutation(
        diffs.tolist(), n_resamples=30_000, seed=20261115, exact_threshold=16
    )
    assert is_exact is False

    scipy_res = scipy_stats.permutation_test(
        (a, b),
        statistic=lambda x, y: np.mean(x - y),
        permutation_type="samples",
        alternative="two-sided",
        n_resamples=30_000,
        random_state=np.random.default_rng(20261115),
    )
    assert abs(custom_p - float(scipy_res.pvalue)) < 0.015


def test_bootstrap_ci_matches_scipy_percentile_bootstrap() -> None:
    rng = np.random.default_rng(7)
    diffs = rng.normal(loc=0.04, scale=0.03, size=34)

    lo, hi = bootstrap_mean_ci(diffs.tolist(), confidence=0.95, n_resamples=20_000, seed=2026)
    scipy_res = scipy_stats.bootstrap(
        (diffs,),
        statistic=np.mean,
        confidence_level=0.95,
        n_resamples=20_000,
        method="percentile",
        random_state=np.random.default_rng(2026),
    )
    assert abs(lo - float(scipy_res.confidence_interval.low)) < 0.002
    assert abs(hi - float(scipy_res.confidence_interval.high)) < 0.002


def test_holm_bonferroni_exact_values() -> None:
    # Input [0.04, 0.01, 0.03] sorts to [0.01, 0.03, 0.04]:
    # 0.01*3=0.03, max(0.03, 0.03*2)=0.06, max(0.06, 0.04*1)=0.06 -> [0.06, 0.03, 0.06]
    adjusted = holm_bonferroni([0.04, 0.01, 0.03])
    assert np.allclose(adjusted, [0.06, 0.03, 0.06], atol=1e-12)


def test_mde_decreases_with_larger_task_count_and_uses_t_distribution() -> None:
    mde_34 = minimum_detectable_effect(paired_std=10.0, n_tasks=34, alpha=0.05, power=0.80)
    mde_136 = minimum_detectable_effect(paired_std=10.0, n_tasks=136, alpha=0.05, power=0.80)
    # Student-t critical values are slightly stricter at df=33 than df=135, so ratio > 2.0
    assert 2.0 < (mde_34 / mde_136) < 2.15
