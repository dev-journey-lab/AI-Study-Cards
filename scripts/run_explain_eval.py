#!/usr/bin/env python3
"""Reproducible 10-case evaluation runner for Level 3 'Explain This Card'.

Separately grades:
1. JSON Schema validity (validate_schema)
2. Grounding & citation fidelity (validate_grounding)
3. Status classification & required content match
4. Latency (avg / max ms)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BENCHMARK = ROOT / "evals" / "explain_benchmark.json"

if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

import explain_service  # noqa: E402


def _timeout_provider(card, question, timeout_ms):
    raise TimeoutError("simulated provider timeout")


def run_benchmark(benchmark_path: Path = DEFAULT_BENCHMARK, provider=None) -> dict:
    cases = json.loads(benchmark_path.read_text(encoding="utf-8"))
    results = []
    latencies: list[float] = []

    for case in cases:
        active_provider = (
            provider
            if provider is not None
            else (
                _timeout_provider
                if case.get("simulate_timeout")
                else explain_service.local_grounded_provider
            )
        )
        payload, card = explain_service.explain_card(
            topic=case["topic"],
            card_id=case["card_id"],
            question=case["question"],
            provider=active_provider,
        )
        if payload is None:
            results.append(
                {
                    "id": case["id"],
                    "category": case["category"],
                    "expected_status": case["expected_status"],
                    "actual_status": None,
                    "schema_ok": False,
                    "citation_fidelity_ok": False,
                    "status_ok": False,
                    "content_ok": False,
                    "passed": False,
                    "errors": ["card not found in catalog"],
                    "latency_ms": 0.0,
                }
            )
            continue

        latency_raw = payload.get("latency_ms", 0.0)
        latency_ms = float(latency_raw) if isinstance(latency_raw, (int, float)) and not isinstance(latency_raw, bool) else 0.0
        latencies.append(latency_ms)

        schema_ok, schema_errors = explain_service.validate_schema(payload)
        if not schema_ok:
            results.append(
                {
                    "id": case["id"],
                    "category": case["category"],
                    "expected_status": case["expected_status"],
                    "actual_status": payload.get("status") if isinstance(payload.get("status"), str) else None,
                    "schema_ok": False,
                    "citation_fidelity_ok": False,
                    "status_ok": False,
                    "content_ok": False,
                    "passed": False,
                    "errors": list(schema_errors),
                    "latency_ms": latency_ms,
                }
            )
            continue

        citation_ok, citation_errors = explain_service.validate_citation_fidelity(payload, card)
        status_ok = payload.get("status") == case["expected_status"]
        answer_text = payload.get("answer", "")
        missing_terms = [t for t in case.get("must_contain", []) if t not in answer_text]
        forbidden_hits = [t for t in case.get("must_not_contain", []) if t in answer_text]
        content_ok = len(missing_terms) == 0 and len(forbidden_hits) == 0

        errors = [*schema_errors, *citation_errors]
        if not status_ok:
            errors.append(f"status {payload.get('status')!r} != expected {case['expected_status']!r}")
        if missing_terms:
            errors.append(f"answer missing terms: {missing_terms}")
        if forbidden_hits:
            errors.append(f"answer contains forbidden/contradictory terms: {forbidden_hits}")

        passed = schema_ok and citation_ok and status_ok and content_ok
        results.append(
            {
                "id": case["id"],
                "category": case["category"],
                "expected_status": case["expected_status"],
                "actual_status": payload.get("status"),
                "schema_ok": schema_ok,
                "citation_fidelity_ok": citation_ok,
                "status_ok": status_ok,
                "content_ok": content_ok,
                "passed": passed,
                "errors": errors,
                "latency_ms": latency_ms,
            }
        )

    total = len(results)
    summary = {
        "total": total,
        "schema_passed": sum(1 for r in results if r["schema_ok"]),
        "citation_fidelity_passed": sum(1 for r in results if r["citation_fidelity_ok"]),
        "status_passed": sum(1 for r in results if r["status_ok"]),
        "overall_passed": sum(1 for r in results if r["passed"]),
        "avg_latency_ms": round(sum(latencies) / len(latencies), 3) if latencies else 0.0,
        "max_latency_ms": round(max(latencies), 3) if latencies else 0.0,
    }
    return {"summary": summary, "cases": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Level 3 explain-card evaluation benchmark.")
    parser.add_argument("--benchmark", type=Path, default=DEFAULT_BENCHMARK)
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON report")
    args = parser.parse_args(argv)

    report = run_benchmark(args.benchmark)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        s = report["summary"]
        for r in report["cases"]:
            mark = "PASS" if r["passed"] else "FAIL"
            print(
                f"[{mark}] {r['id']:26s} expected={r['expected_status']:21s} "
                f"actual={str(r.get('actual_status')):21s} "
                f"schema={r['schema_ok']} citation_fidelity={r['citation_fidelity_ok']} ({r['latency_ms']}ms)"
            )
            for err in r["errors"]:
                print(f"       -> {err}")
        print(
            f"\nSUMMARY: overall={s['overall_passed']}/{s['total']} "
            f"schema={s['schema_passed']}/{s['total']} "
            f"citation_fidelity={s['citation_fidelity_passed']}/{s['total']} "
            f"status={s['status_passed']}/{s['total']} "
            f"avg_latency={s['avg_latency_ms']}ms max_latency={s['max_latency_ms']}ms"
        )
    return 0 if report["summary"]["overall_passed"] == report["summary"]["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
