"""Evaluation metrics and promotion gates."""
from __future__ import annotations

from math import isfinite


def wape(actual: list[float], predicted: list[float]) -> float:
    if len(actual) != len(predicted) or not actual:
        raise ValueError("actual and predicted must have the same non-zero length")
    denominator = sum(abs(float(value)) for value in actual)
    if denominator == 0:
        raise ValueError("WAPE is undefined when all actual values are zero")
    numerator = sum(abs(float(a) - float(p)) for a, p in zip(actual, predicted))
    return numerator / denominator


def promotion_gate(
    candidate_metric: float,
    baseline_metric: float,
    target_metric: float,
    minimum_relative_improvement: float = 0.05,
) -> dict:
    """Require a finite metric, target compliance and improvement over baseline."""
    values = (candidate_metric, baseline_metric, target_metric, minimum_relative_improvement)
    if not all(isfinite(float(value)) for value in values):
        raise ValueError("Promotion metrics must be finite numbers")
    if baseline_metric <= 0 or target_metric < 0 or not 0 <= minimum_relative_improvement < 1:
        raise ValueError("Invalid baseline, target or improvement threshold")
    relative_improvement = (baseline_metric - candidate_metric) / baseline_metric
    passes = (
        candidate_metric <= target_metric
        and relative_improvement >= minimum_relative_improvement
    )
    return {
        "passed": passes,
        "candidate_metric": candidate_metric,
        "baseline_metric": baseline_metric,
        "target_metric": target_metric,
        "relative_improvement": relative_improvement,
        "minimum_relative_improvement": minimum_relative_improvement,
    }
