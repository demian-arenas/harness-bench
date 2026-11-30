"""Hypothesis property tests for paired statistical invariants."""

from __future__ import annotations

import itertools

import numpy as np
from hypothesis import given, settings
from hypothesis import strategies as st

from harness_bench.stats import (
    bootstrap_mean_ci,
    holm_bonferroni,
    paired_sign_flip_permutation,
)


@settings(max_examples=40, deadline=None)
@given(
    diffs=st.lists(
        st.floats(min_value=-100.0, max_value=100.0, allow_nan=False, allow_infinity=False),
        min_size=3,
        max_size=12,
    )
)
def test_exact_permutation_sign_and_order_invariance(diffs: list[float]) -> None:
    p_orig, exact_orig = paired_sign_flip_permutation(diffs, exact_threshold=12)
    p_neg, exact_neg = paired_sign_flip_permutation([-x for x in diffs], exact_threshold=12)
    p_rev, exact_rev = paired_sign_flip_permutation(list(reversed(diffs)), exact_threshold=12)

    assert exact_orig and exact_neg and exact_rev
    assert 0.0 < p_orig <= 1.0
    assert abs(p_orig - p_neg) < 1e-12
    assert abs(p_orig - p_rev) < 1e-12


@settings(max_examples=40, deadline=None)
@given(n=st.integers(min_value=2, max_value=25))
def test_zero_difference_vector_has_pvalue_one_and_zero_ci(n: int) -> None:
    zeros = [0.0] * n
    p_val, _ = paired_sign_flip_permutation(zeros, n_resamples=500, seed=1)
    lo, hi = bootstrap_mean_ci(zeros, n_resamples=500, seed=1)
    assert p_val == 1.0
    assert lo == 0.0 and hi == 0.0


@settings(max_examples=40, deadline=None)
@given(
    values=st.lists(
        st.floats(min_value=-50.0, max_value=50.0, allow_nan=False, allow_infinity=False),
        min_size=4,
        max_size=30,
    )
)
def test_bootstrap_ci_bounds_order_and_sign_symmetry(values: list[float]) -> None:
    lo, hi = bootstrap_mean_ci(values, n_resamples=1000, seed=99)
    neg_lo, neg_hi = bootstrap_mean_ci([-v for v in values], n_resamples=1000, seed=99)

    assert lo <= hi + 1e-12
    assert min(values) - 1e-9 <= lo <= max(values) + 1e-9
    assert min(values) - 1e-9 <= hi <= max(values) + 1e-9
    assert abs(neg_lo - (-hi)) < 1e-9
    assert abs(neg_hi - (-lo)) < 1e-9


@settings(max_examples=50, deadline=None)
@given(
    p_vals=st.lists(
        st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
        min_size=1,
        max_size=15,
    )
)
def test_holm_dominance_and_order_preservation(p_vals: list[float]) -> None:
    adj = holm_bonferroni(p_vals)
    assert len(adj) == len(p_vals)
    for raw, corr in zip(p_vals, adj, strict=True):
        assert raw - 1e-12 <= corr <= 1.0

    # Sorted by raw p-value, adjusted p-values must be non-decreasing
    order = np.argsort(p_vals, kind="stable")
    sorted_adj = [adj[int(i)] for i in order]
    for a, b in itertools.pairwise(sorted_adj):
        assert a <= b + 1e-12
