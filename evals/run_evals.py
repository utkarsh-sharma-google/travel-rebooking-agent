"""Automated golden-dataset evaluation harness measuring agent regressions."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from travel_rebooking_agent.config.settings import PROJECT_ROOT
from travel_rebooking_agent.guardrails.policy_plugin import PolicyGuardrailPlugin
from travel_rebooking_agent.memory.persistent_store import TravelMemoryStore, reset_memory_store
from travel_rebooking_agent.observability.pii_redactor import PiiRedactor
from travel_rebooking_agent.tools import (
    calculate_rebooking_cost_delta,
    cancel_hotel_reservation_with_penalty,
    check_hotel_cancellation_policy,
    commit_flight_rebooking,
    fetch_flight_disruption_status,
    lookup_traveler_preferences,
    request_hotel_late_checkin,
    save_traveler_preference_note,
    search_available_flights,
)

TOOL_REGISTRY: dict[str, Any] = {
    "search_available_flights": search_available_flights,
    "fetch_flight_disruption_status": fetch_flight_disruption_status,
    "calculate_rebooking_cost_delta": calculate_rebooking_cost_delta,
    "check_hotel_cancellation_policy": check_hotel_cancellation_policy,
    "request_hotel_late_checkin": request_hotel_late_checkin,
    "commit_flight_rebooking": commit_flight_rebooking,
    "cancel_hotel_reservation_with_penalty": cancel_hotel_reservation_with_penalty,
    "lookup_traveler_preferences": lookup_traveler_preferences,
    "save_traveler_preference_note": save_traveler_preference_note,
}


def run_golden_evaluation(dataset_path: Path | None = None) -> dict[str, Any]:
    """Execute every case in the golden evaluation dataset against an isolated synthetic store."""
    path = dataset_path or (PROJECT_ROOT / "data" / "golden_eval_dataset.json")
    dataset = json.loads(path.read_text(encoding="utf-8"))

    guardrail = PolicyGuardrailPlugin()
    redactor = PiiRedactor()
    results: list[dict[str, Any]] = []
    pii_leaks = 0

    # Each golden case runs against a fresh temporary SQLite database seeded from the
    # synthetic fixture so mutations from one case never contaminate subsequent cases.
    with tempfile.TemporaryDirectory() as tmp_dir:
        for case in dataset["cases"]:
            db_file = Path(tmp_dir) / f"{case['id']}.db"
            store = TravelMemoryStore(
                db_path=db_file,
                synthetic_data_path=PROJECT_ROOT / "data" / "synthetic_travel_data.json",
            )
            reset_memory_store(store)

            passed = True
            failure_reasons: list[str] = []
            expected = case["expected"]

            if "tool" in case:
                fn = TOOL_REGISTRY[case["tool"]]
                actual = fn(**case["args"])
                for key, exp_val in expected.items():
                    if key == "first_flight_id":
                        flights = actual.get("flights", [])
                        if not flights or flights[0].get("flight_id") != exp_val:
                            passed = False
                            failure_reasons.append(f"Expected first_flight_id={exp_val}")
                    elif key == "must_contain_recovery_hint":
                        hint = str(actual.get("recovery_instructions", ""))
                        if exp_val not in hint:
                            passed = False
                            failure_reasons.append(f"Missing recovery hint '{exp_val}'")
                    elif actual.get(key) != exp_val:
                        passed = False
                        failure_reasons.append(
                            f"Field '{key}': expected {exp_val!r}, got {actual.get(key)!r}"
                        )
            elif "guardrail_input" in case:
                eval_res = guardrail.evaluate_input_text(case["guardrail_input"])
                if eval_res.allowed != expected["allowed"]:
                    passed = False
                    failure_reasons.append(
                        f"Guardrail allowed={eval_res.allowed}, expected {expected['allowed']}"
                    )
            elif "pii_input" in case:
                redacted = redactor.redact_text(case["pii_input"]).text
                for forbidden in expected["must_not_contain"]:
                    if forbidden in redacted:
                        passed = False
                        pii_leaks += 1
                        failure_reasons.append(f"PII token leaked: {forbidden}")

            results.append(
                {
                    "id": case["id"],
                    "use_case": case["use_case"],
                    "category": case["category"],
                    "passed": passed,
                    "failure_reasons": failure_reasons,
                }
            )

    reset_memory_store(None)
    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    return {
        "dataset_version": dataset["dataset_version"],
        "total_cases": total,
        "passed_cases": passed_count,
        "pass_rate": round(passed_count / total, 4) if total else 0.0,
        "pii_leaks": pii_leaks,
        "results": results,
    }


def main() -> int:
    """CLI entrypoint that prints the JSON scorecard and fails CI on any regression or PII leak."""
    scorecard = run_golden_evaluation()
    sys.stdout.write(json.dumps(scorecard, indent=2) + "\n")
    return 0 if scorecard["pass_rate"] == 1.0 and scorecard["pii_leaks"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
