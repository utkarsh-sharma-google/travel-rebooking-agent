"""Automated pytest gate executing the golden evaluation dataset."""

from __future__ import annotations

from evals.run_evals import run_golden_evaluation


def test_golden_evaluation_suite_passes_with_zero_regressions() -> None:
    """Assert 100% pass rate and 0 PII leaks across all golden dataset cases."""
    scorecard = run_golden_evaluation()
    assert scorecard["total_cases"] >= 10
    assert scorecard["pii_leaks"] == 0
    assert scorecard["pass_rate"] == 1.0, f"Golden eval regressions: {scorecard['results']}"
