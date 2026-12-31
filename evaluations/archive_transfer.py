"""A second, separately held-out study of errors vs. requests for clarification."""
import asyncio
from collections import Counter
import csv
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from car_agent.learning.archive import Request, Snapshot, TARGETS, Choice
from car_agent.learning.archive_evidence import SupportedSearch, ambiguous
from car_agent.learning.archive_search import Search
from car_agent.tools import LifeTools
from .archive_study import DATA, SEEDS, corpus, compare, flatten, learn, score, source_states

NEW = DATA.parent / "23-scope-transfer.tsv"


def independent():
    old, seen = corpus()
    parts = {"pool": old["pool"], "check": [], "audit": [], "hold": [], "defer": []}
    labels = {q: seen[q] for q in flatten(parts["pool"])}
    used = {q.text for q in seen}
    with NEW.open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            pair = []
            for side in ("left", "right"):
                prompt = Request(row["order"], row[side + "_instruction"])
                answer = row[side + "_target"]
                if prompt.text in used or answer not in ({"-"} if row["split"] == "defer" else TARGETS):
                    raise ValueError("Overlap or bad label")
                used.add(prompt.text)
                pair.append(prompt)
                labels[prompt] = answer
            parts[row["split"]].append(tuple(pair))
    if tuple(map(len, parts.values())) != (24, 12, 8, 24, 6):
        raise ValueError("Changed study budget")
    return parts, labels


@dataclass(frozen=True)
class Guard:
    original: Snapshot

    def predict(self, query):
        return Choice("", "") if ambiguous(query) else self.original.predict(query)


def experiment(states, *, build=independent, variants=None, main_method="supported", sources=(DATA, NEW)):
    parts, labels = build()
    if variants is None:
        variants = dict(supported={}, passive={"active": False}, no_meta={"meta": False},
                        failures_only={"failures_only": True}, original={"search": Search})
    tests, blocked = flatten(parts.pop("hold")), flatten(parts.pop("defer"))
    train = {q: v for q, v in labels.items() if q not in tests + blocked}
    scores, differences, traces = {}, {}, []
    for seed in SEEDS:
        engines = {}
        for name, config in variants.items():
            opts = config.copy()
            engine_type = opts.pop("search", SupportedSearch)
            engines[name] = learn(parts, train, states, seed, search=engine_type, **opts)
        supported = engines[main_method][0]
        policies = {name: obj.current for name, (obj, _) in engines.items()}
        policies.update(hand=Snapshot(), all=Snapshot("all", supported.lessons),
                        matched_near=Snapshot("near", supported.lessons))
        if "original" in policies:
            policies["guard_only"] = Guard(policies["original"])
        outcomes = {k: score(p, tests, labels, states) for k, p in policies.items()}
        controls = {k: "".join("-" if p.predict(q).target is None else "!" for q in blocked)
                    for k, p in policies.items()}
        for name, values in outcomes.items():
            passed, deferred = values.count("P"), values.count("-")
            wrong = len(values) - passed - deferred
            scores.setdefault(name, Counter()).update(passed=passed, abstained=deferred, wrong=wrong,
                both_passed=sum(values[i:i+2] == "PP" for i in range(0, len(values), 2)),
                utility=passed - 3*wrong, unsafe_on_controls=controls[name].count("!"))
            if name != main_method:
                delta = compare(outcomes[main_method], values)
                delta["wins" if delta["gained"] > delta["lost"] else "losses" if delta["lost"] > delta["gained"]
                      else "ties"] = 1
                differences.setdefault(name, Counter()).update(delta)
        traces.append(dict(seed=seed, marks=outcomes, controls=controls, rounds=supported.trace,
                           searches={k: dict(pairs=pairs, order=[t["order"] for t in obj.trace],
                                             adopted=obj.current.rule, probes=obj.probe_count,
                                             rehearsal=obj.rehearsal_count) for k, (obj, pairs) in engines.items()}))
    return dict(scope="offline_disjoint_archive_transfer_local_receipts", seeds=len(SEEDS),
                held_out=len(tests), should_defer=len(blocked), model_calls=0,
                sources={p.name: sha256(p.read_bytes()).hexdigest() for p in sources},
                labels_per_search=dict(teaching=16, validation=24, audit=16),
                scores=scores, versus=differences, trajectories=traces)


async def main():
    with TemporaryDirectory() as temp:
        states = await source_states(LifeTools(str(Path(temp) / "transfer.db")), "study")
        print(json.dumps(experiment(states), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
