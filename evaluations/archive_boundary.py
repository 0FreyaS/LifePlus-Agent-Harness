"""Fresh holdout for whole-span induction vs. fragment reuse."""
import asyncio
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from car_agent.learning.archive import Request, TARGETS
from car_agent.learning.archive_evidence import SupportedSearch
from car_agent.learning.archive_span import CheckedSearch, SpanSearch
from car_agent.tools import LifeTools
from .archive_transfer import DATA, NEW, corpus, experiment, flatten, independent, source_states

CHALLENGE = DATA.parent / "25-boundary-challenge.tsv"


def challenge():
    parts, previous = independent()
    used = {q.text for q in (*corpus()[1], *previous)}
    parts["hold"], parts["defer"] = [], []
    answers = {q: previous[q] for subset in parts.values() for q in flatten(subset)}
    with CHALLENGE.open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            pair = []
            if row["split"] not in ("hold", "defer"):
                raise ValueError("Cannot change training questions")
            for side in ("left", "right"):
                q = Request(row["order"], row[side + "_instruction"])
                answer = row[side + "_target"]
                if q.text in used or answer not in ({"-"} if row["split"] == "defer" else TARGETS):
                    raise ValueError("Invalid boundary case")
                used.add(q.text)
                pair.append(q)
                answers[q] = answer
            parts[row["split"]].append(tuple(pair))
    if len(parts["hold"]) != 24 or len(parts["defer"]) != 6:
        raise ValueError("Missing boundary case")
    return parts, answers


def compare_boundaries(states):
    variants = dict(checked={}, no_meta={"meta": False}, passive={"active": False},
                    failures_only={"failures_only": True})
    for options in variants.values():
        options["search"] = CheckedSearch
    variants.update(span_only={"search": SpanSearch}, fragments={"search": SupportedSearch})
    return experiment(states, build=challenge, variants=variants, main_method="checked", sources=(DATA, NEW, CHALLENGE))


async def main():
    with TemporaryDirectory() as temp:
        states = await source_states(LifeTools(str(Path(temp) / "challenge.db")), "trial")
        print(json.dumps(compare_boundaries(states), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
