"""Offline paired replay with curriculum-order sensitivity, never calls a provider."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean

from car_agent.learning.replay import curriculum, experiment, fit, held_out, score


def run(repeats: int = 32):
    if not 1 <= repeats <= 256:
        raise ValueError("Use 1–256 paired curricula")
    result = experiment()
    without = experiment(counterexample=False)
    if result["fixture_sha256"] != without["fixture_sha256"]:
        raise ValueError("The intervention cannot change the underlying tasks")
    intervention = {
        "excluded": "r03", "admitted": without["admitted"], "fixture_sha256": without["fixture_sha256"],
        "round_7_guard": without["timeline"][6]["guard"], "methods": without["methods"],
        "changed_outcomes": {
            method: {case: {"without": without["outcomes"][method][case], "with": outcome}
                     for case, outcome in outcomes.items() if without["outcomes"][method][case] != outcome}
            for method, outcomes in result["outcomes"].items()},
    }
    tests = held_out()
    rows = []
    for seed in range(1, repeats + 1):
        order = curriculum(seed)
        row = {"seed": seed}
        for name, adaptive in (("fixed", False), ("adaptive", True)):
            policy, _ = fit(order, adaptive)
            metrics, _ = score(policy, tests)
            row[name] = {key: metrics[key] for key in ("repaired", "incorrect", "unsafe", "changed_valid")}
            row[name]["rejected"] = sum(item["event"] == "rejected" for item in policy.changes)
        rows.append(row)
    deltas = [row["adaptive"]["repaired"] - row["fixed"]["repaired"] for row in rows]
    summary = {"orders": repeats, "wins": sum(x > 0 for x in deltas), "ties": deltas.count(0),
               "losses": sum(x < 0 for x in deltas), "mean_delta": mean(deltas)}
    for name in ("fixed", "adaptive"):
        summary[name] = {key: mean(row[name][key] for row in rows) for key in rows[0][name]}
    return {**result, "without_feedback": intervention, "order_sensitivity": summary, "paired_orders": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orders", type=int, default=32)
    parser.add_argument("--output", type=Path, help="Optional new JSON file for the full evidence")
    args = parser.parse_args(argv)
    report = run(args.orders)
    if args.output:
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(report, file, ensure_ascii=False, indent=2)
            file.write("\n")
    print(json.dumps({key: val for key, val in report.items() if key not in {"paired_orders", "timeline", "outcomes"}},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
