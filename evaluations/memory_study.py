"""Build the read-only learning center view from public categorical marks."""
import argparse
import json
from pathlib import Path

from .memory_replay import ARMS, MODELS, verify


def study(card):
    teaching, items = {}, {}

    def collect(case, details):
        if case.key.startswith("teach/"):
            teaching[case.key] = case.request
        if case.key.startswith("final/"):
            items[case.key] = dict(request=case.request, arms=details)

    report = verify(card, visit=collect)
    rounds = [{**step, **order} for step, order in zip(report["history"], report["proposal_order"], strict=True)]
    examples = {}
    groups = {}
    for name, summary in report["final"].items():
        scores = {}
        for arm, row in summary["arms"].items():
            scores[arm] = {k: v for k, v in row.items() if k not in ("errors", "same_prompt_share")}
        groups[name] = dict(pairs=summary["complete_pairs"], excluded=summary["excluded_items"], scores=scores,
                            changes={a: {} for a in ARMS if a != "validated"})
    for key, item in items.items():
        _, _, family, side = key.split("/")
        mate = key[:-1] + ("1" if side == "0" else "0")
        if mate not in items or any(v["verdict"] in (None, "unobserved")
                                    for k in (key, mate) for v in items[k]["arms"].values()):
            continue
        group = "held_out" if family in ("chain", "two_sources") else "seen"
        validated = item["arms"]["validated"]["verdict"] == "pass"
        for arm in groups[group]["changes"]:
            if (item["arms"][arm]["verdict"] == "pass") == validated:
                continue
            direction = "gain" if validated else "loss"
            for kind in (group, family):
                # First chronologically, independently in each direction. No cherry-picking.
                if groups[kind]["changes"][arm].setdefault(direction, key) == key:
                    examples[key] = item
                    examples[mate] = items[mate]
    for group in groups.values():
        for arm, changes in group["changes"].items():
            for direction, metric in (("gain", "validated_gains"), ("loss", "validated_losses")):
                if (direction in changes) != bool(group["scores"][arm][metric]):
                    raise ValueError("Example coverage differs from measured changes")
    selected = {k for item in examples.values() for info in item["arms"].values() for k in info["examples"]}
    return dict(observations=report["observations"], unknown=report["unknown"], rounds=rounds, groups=groups, examples=examples,
                teaching={k: v for k, v in teaching.items() if k in selected})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("marks", type=Path)
    data = json.loads(parser.parse_args().marks.read_text(encoding="utf-8"))
    print(json.dumps({name: study(data[name]) for name in MODELS}, ensure_ascii=False, indent=2))
