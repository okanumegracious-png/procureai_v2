"""Evaluation metrics and KPI promotion gates."""
from math import isfinite

def wape(actual,predicted):
    if len(actual)!=len(predicted) or not actual: raise ValueError("actual and predicted must have same non-zero length")
    denominator=sum(abs(float(v)) for v in actual)
    if denominator==0: raise ValueError("WAPE undefined when actual values are all zero")
    return sum(abs(float(a)-float(p)) for a,p in zip(actual,predicted))/denominator

def promotion_gate(candidate_metric,baseline_metric,target_metric,minimum_relative_improvement=0.05):
    vals=(candidate_metric,baseline_metric,target_metric,minimum_relative_improvement)
    if not all(isfinite(float(v)) for v in vals): raise ValueError("Promotion metrics must be finite")
    if baseline_metric<0 or target_metric<0 or not 0<=minimum_relative_improvement<1: raise ValueError("Invalid gate inputs")
    if baseline_metric==0:
        return {"passed":False,"candidate_metric":candidate_metric,"baseline_metric":baseline_metric,
            "target_metric":target_metric,"relative_improvement":None,
            "minimum_relative_improvement":minimum_relative_improvement,"reason":"baseline_at_zero_error_floor"}
    improvement=(baseline_metric-candidate_metric)/baseline_metric
    passed=candidate_metric<=target_metric and improvement>=minimum_relative_improvement
    return {"passed":passed,"candidate_metric":candidate_metric,"baseline_metric":baseline_metric,
        "target_metric":target_metric,"relative_improvement":improvement,
        "minimum_relative_improvement":minimum_relative_improvement,
        "reason":None if passed else "candidate_did_not_meet_both_gates"}
