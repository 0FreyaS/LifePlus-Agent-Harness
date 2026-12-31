"""Compare real first drafts with controlled repairs. Defaults to a free oracle rehearsal."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path

from .learning_probes import TrialGroup, probes, score
from .openai_meter import Ledger, NANO, RATES, StopRun, amount, client, payload, send


def source_digest() -> str:
    """Bind paid resume to the generating, validating, scoring and learning code."""
    root = Path(__file__).resolve().parents[1]
    files = [Path("evaluations", name + ".py") for name in (
        "learning_probes", "learning_openai", "openai_meter", "learning_transfer", "planner_cases")]
    files += [Path("src/car_agent", name + ".py") for name in (
        "task_planning", "domain_understanding", "intent_schema", "execution_verification", "bindings",
        "freshness", "route_geometry", "learning/evolution", "learning/repairs")]
    checksums = {f.as_posix(): sha256((root / f).read_bytes()).hexdigest() for f in files}
    return sha256(json.dumps(checksums, sort_keys=True).encode()).hexdigest()


def paired_changes(rows: list, baseline: str, candidate: str) -> dict:
    """Equal net totals may hide a lost capability and a new one."""
    gained, lost, unsafe = Counter(), Counter(), Counter()
    compared = 0
    for row in rows:
        sample = row["score"]
        methods = sample["methods"]
        if baseline not in methods or candidate not in methods:
            continue
        compared += 1
        before, after = methods[baseline], methods[candidate]
        if after == "correct" and before != "correct":
            gained[sample["family"]] += 1
        if before == "correct" and after != "correct":
            lost[sample["family"]] += 1
        if before != "incorrect" and after == "incorrect":
            unsafe[sample["family"]] += 1
    return {"compared": compared, "gained": gained, "lost": lost, "new_errors": unsafe,
            "net_correct": gained.total() - lost.total()}


def matched_models(rows: list[dict], models: list[str]) -> dict:
    """Compare only the same round, prompt type and task with two settled responses."""
    left, right = models
    by_model = {model: {} for model in models}
    for row in rows:
        model, run, phase, key = row["id"].split("/")
        identity = (run, phase, key)
        if identity in by_model[model] or phase != row["score"]["phase"]:
            raise ValueError("Duplicate probe or mismatched phase in paired results")
        by_model[model][identity] = row
    result = {}
    for phase in ("fit", "test", "clean"):
        keys = {m: {k for k in by_model[m] if k[1] == phase} for m in models}
        paired = keys[left] & keys[right]
        passed = {m: {k for k in paired if by_model[m][k]["score"]["passed"]} for m in models}
        usd = {m: [sum(by_model[m][k]["usage"][bound] for k in paired) / NANO
                   for bound in ("low", "high")] for m in models}
        result[phase] = {
            "pairs": len(paired), "unpaired": {m: len(keys[m] - paired) for m in models},
            "both_passed": len(passed[left] & passed[right]),
            "neither_passed": len(paired - passed[left] - passed[right]),
            "only_passed": {left: len(passed[left] - passed[right]), right: len(passed[right] - passed[left])},
            "paired_estimate_usd": usd,
        }
    return result


def summarize(rows: list, *, live: bool) -> dict:
    groups = {}
    for model in sorted({r["id"].split("/")[0] for r in rows}):
        model_rows = [r for r in rows if r["id"].split("/")[0] == model]
        stats = {}
        for phase in ("fit", "test", "clean"):
            subset = [r for r in model_rows if r["score"]["phase"] == phase]
            methods = {}
            for r in subset:
                for k, value in r["score"]["methods"].items():
                    methods.setdefault(k, Counter())[value] += 1
            stats[phase] = {"n": len(subset), "contract_valid": sum(r["score"]["valid"] for r in subset),
                            "passed": sum(r["score"]["passed"] for r in subset), "local_predictions": methods}
            if phase != "fit":
                stats[phase]["paired"] = {
                    "adaptation": paired_changes(subset, "fixed", "adaptive"),
                    "transfer": paired_changes(subset, "adaptive", "transfer"),
                    "packing": paired_changes(subset, "transfer", "packed"),
                    "versus_expanded": paired_changes(subset, "expanded", "packed"),
                    "transfer_packed": paired_changes(subset, "packed_direct", "packed")}
            if live and subset:
                times = sorted(r["usage"]["elapsed_ms"] for r in subset)
                stats[phase]["elapsed_ms"] = {f"p{p}": times[math.ceil(p / 100 * len(times)) - 1] for p in (50, 95)}
                stats[phase]["tokens"] = {k: sum(r["usage"][k] for r in subset)
                                          for k in ("input", "cached", "output", "reasoning", "total")}
                stats[phase]["unknown_cache_writes"] = sum(r["usage"]["written"] is None for r in subset)
        groups[model] = stats
    return {"scope": "model_planner_only" if live else "synthetic_oracle_rehearsal",
            "model_calls_with_usage": len(rows) if live else 0, "tool_calls": 0, "groups": groups}


def campaign(models, rounds, *, http=None, ledger=None, target=0):
    """One model's outputs can never teach another model, round or evaluation split."""
    live = ledger is not None
    if live != (http is not None) or live and not target:
        raise ValueError("Live runs require a connection, a ledger and an explicit target")
    rehearsed = []
    reason = "all_rounds_completed"
    failure = False
    try:
        for n in range(rounds):
            groups = {model: TrialGroup() for model in models}
            for split, probe in probes(n):
                for phase in (("fit",) if split == "fit" else ("test", "clean")):
                    for model in models:
                        identifier = f"{model}/{n}/{phase}/{probe.key}"
                        group = groups[model]
                        before = {} if phase == "clean" else group.predict(probe)
                        if not live:
                            result = score(probe, probe.expected.model_dump_json(), phase, group, before)
                            row = {"id": identifier, "score": result}
                            rehearsed.append(row)
                        else:
                            if ledger.totals()[0] >= target:
                                raise StopRun("Target reached")
                            body = payload(model, probe.messages(clean=phase == "clean"))
                            row = ledger.begin(identifier, body)
                            if row is None:
                                usage, response = send(http, body)
                                result = score(probe, response, phase, group, before)
                                row = ledger.finish(identifier, usage, result)
                        if phase == "fit":
                            group.observe(probe, row["score"]["passed"])
            if live:
                low, high, _ = ledger.totals()
                print(f"Completed round {n + 1}. Estimated USD {low/NANO:.5f}–{high/NANO:.5f}", flush=True)
    except StopRun as exc:
        reason = str(exc)
        failure = reason not in {"Target reached", "Next maximum cost exceeds remaining budget"}
    rows = ledger.entries() if live else rehearsed
    report = summarize(rows, live=live)
    if live and len(models) == 2:
        report["matched_models"] = matched_models(rows, models)
    report["stop_reason"] = reason
    if live:
        low, high, pending = ledger.totals()
        report.update(estimate_usd=[low / NANO, high / NANO], reserved_unsettled=pending,
                      target_reached=low >= target, budget_usd=ledger.cap / NANO)
    return report, failure


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--run-live", action="store_true", help="Allow metered OpenAI requests")
    parser.add_argument("--paired", action="store_true", help="Add GPT-6.2 Sol to the GPT-5.6 Luna stream")
    parser.add_argument("--budget-usd", type=amount)
    parser.add_argument("--target-usd", type=amount)
    parser.add_argument("--journal", type=Path, help="A new local .sqlite3 journal. Required in live mode.")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.rounds <= 1024:
        parser.error("Choose 1 to 1024 rounds")
    if not args.run_live:
        if args.resume or args.journal or args.paired or args.budget_usd or args.target_usd:
            parser.error("Live options require --run-live")
        report, failed = campaign(["oracle"], args.rounds)
    else:
        if not args.budget_usd or not args.journal or args.journal.suffix != ".sqlite3":
            parser.error("Paid requests require --budget-usd and a local --journal PATH.sqlite3")
        target = args.target_usd or args.budget_usd
        if target > args.budget_usd:
            parser.error("Target must not exceed the budget")
        models = list(RATES) if args.paired else ["gpt-5.6-luna"]
        config = {"models": models, "rounds": args.rounds, "cap": args.budget_usd, "target": target,
                  "source": source_digest()}
        try:
            with client() as http, closing(Ledger(args.journal, config, resume=args.resume)) as ledger:
                report, failed = campaign(models, args.rounds, http=http, ledger=ledger, target=target)
                report["source_sha256"] = config["source"]
        except (StopRun, ValueError) as exc:
            parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if failed:
        raise SystemExit(1)
    return report


if __name__ == "__main__":
    main()
