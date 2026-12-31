"""V1 only. Attribute coverage gaps to families without exposing model text."""
from collections import Counter
import json
from pathlib import Path

from .memory_replay import FAMILIES, MODELS, verify

ARCHIVE = Path(__file__).parent / "learning/20-memory-v1.json"


def diagnose(card):
    final = {}

    def collect(case, details):
        if case.key.startswith("final/"):
            final[case.key] = details

    report = verify(card, visit=collect)
    gaps = {name: Counter() for name in FAMILIES}
    for key, row in final.items():
        mate = key[:-1] + ("1" if key.endswith("0") else "0")
        if mate not in final or any(a["verdict"] in (None, "unobserved")
                                    for k in (key, mate) for a in final[k].values()):
            continue
        family = key.split("/")[2]
        counts = gaps[family]
        counts["items"] += 1
        for arm in ("validated", "all"):
            counts[arm + "_same_family"] += any(k.split("/")[2] == family for k in row[arm]["examples"])
        if row["all"]["verdict"] == "pass" and row["validated"]["verdict"] != "pass":
            counts["all_only"] += 1
            counts["validated_" + row["validated"]["verdict"]] += 1
        if row["all"]["verdict"] != "pass" and row["validated"]["verdict"] == "pass":
            counts["validated_only"] += 1
    return dict(observations=report["observations"], unknown=report["unknown"], gaps=gaps,
                order=report["proposal_order"], final=report["final"])


if __name__ == "__main__":
    cards = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    print(json.dumps({m: diagnose(cards[m]) for m in MODELS}, indent=2))
