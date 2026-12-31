"""Fixed-budget policy comparisons over fresh, manually annotated archive instructions."""
import asyncio
from collections import Counter
import csv
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from car_agent.bindings import resolve_binding
from car_agent.execution_verification import verify_execution
from car_agent.learning.archive import Request, Snapshot, SOURCES, TARGETS
from car_agent.learning.archive_search import Feedback, Search
from car_agent.tools import LifeTools

DATA = Path(__file__).parent / "learning/21-archive-tasks.tsv"
SEEDS = range(32)


def corpus():
    parts = dict(pool=[], check=[], audit=[], hold=[])
    labels = {}
    with DATA.open(encoding="utf-8") as source:
        for row in csv.DictReader(source, delimiter="\t"):
            pair = []
            for side in ("left", "right"):
                prompt = Request(row["order"], row[side + "_instruction"])
                label = row[side + "_target"]
                if prompt in labels or label not in TARGETS:
                    raise ValueError("Duplicate or invalid annotation")
                pair.append(prompt)
                labels[prompt] = label
            if labels[pair[0]] == labels[pair[1]]:
                raise ValueError("Contrast did not change the target")
            parts[row["split"]].append(tuple(pair))
    if [len(p) for p in parts.values()] != [24, 12, 8, 24]:
        raise ValueError("Changed study budget")
    return parts, labels


async def source_states(tools, owner):
    """Seed disposable lists and read back actual IDs in the tool's returned order."""
    for i in range(3):
        future = datetime.now(timezone.utc) + timedelta(days=i + 1)
        for name, kwargs in (("create_reminder", dict(remind_at=future.isoformat())),
                             ("save_itinerary", dict(details={"place": f"场馆{i}"}))):
            receipt = await tools.call(name, dict(user_id=owner, title=f"事项{i}",
                                                 idempotency_key=f"fixture-{name}-{i}", **kwargs))
            if not receipt["ok"] or receipt.get("simulated"):
                raise ValueError("Fixture write failed")
    states = {}
    for key, action in (("r", "list_reminders"), ("i", "list_itineraries")):
        receipt = await tools.call(action, {"user_id": owner})
        state = dict(status="completed", domain="planning", mode="live", action=action,
                     slots={}, tool_result=receipt)
        proof = verify_execution(state)
        if (not proof["contract_valid"] or not proof["positive_result"] or len(receipt["items"]) != 3
                or any(row["user_id"] != owner for row in receipt["items"])):
            raise ValueError("Untrusted or incomplete source")
        states[key] = state
    return states


def reference(states, answer):
    receipt = states[answer[0]]["tool_result"]
    return receipt if answer[1] == "0" else receipt["items"][int(answer[1]) - 1]


def correct(request, target, answer, states):
    if target is None:
        return False
    plan = request.plan(target)
    a, b, task = plan.tasks
    if [a.query, b.query] != [SOURCES[k] for k in request.order] or task.depends_on != [answer[0]]:
        return False
    path = task.bind_slots["details"]
    actual = resolve_binding(states[path.split(".")[0]], "details", path)
    return target == answer and actual == reference(states, answer)


def teacher(request, labels, states):
    answer = labels[request]
    return Feedback(request, answer, correct(request, answer, answer, states))


def judge(policy, questions, labels, states, *, risk=False):
    verdicts = {}
    for q in questions:
        target = policy.predict(q).target
        passed = correct(q, target, labels[q], states)
        mark = "pass" if passed else "defer" if target is None else "wrong"
        verdicts[q] = mark if risk else passed
    return verdicts


def flatten(pairs):
    return tuple(q for pair in pairs for q in pair)


def learn(parts, labels, states, seed, *, search=Search, **options):
    rng = Random(seed)
    pool, check, audit = (list(parts[k]) for k in ("pool", "check", "audit"))
    for data in (pool, check, audit):
        rng.shuffle(data)
    engine = search(**options)
    selected = []
    for n in range(4):
        choice = engine.choose(pool)
        selected.append([parts["pool"].index(p) for p in choice])
        for p in choice:
            pool.remove(p)
        engine.teach(teacher(q, labels, states) for q in flatten(choice))
        validation = flatten(check[n*3:n*3+3])
        review = flatten(audit[n*2:n*2+2])
        engine.review(lambda p: judge(p, validation, labels, states, risk=engine.include_risk),
                      lambda p: judge(p, review, labels, states, risk=engine.include_risk))
    engine.freeze()
    if len(engine.spent) != 56 or len(engine.lessons) != 16:
        raise ValueError("Unequal label budget")
    return engine, selected


def score(policy, questions, labels, states):
    marks = []
    for q in questions:
        result = policy.predict(q)
        if not result.target:
            marks.append("-")
        elif correct(q, result.target, labels[q], states):
            marks.append("P")
        else:
            marks.append({frozenset({0}): "S", frozenset({1}): "E",
                          frozenset({0, 1}): "B"}[result.errors(labels[q])])
    return "".join(marks)


def compare(a, b):
    if not a or len(a) != len(b):
        raise ValueError("Unmatched outcomes")
    return dict(gained=sum(x == "P" and y != "P" for x, y in zip(a, b)),
                lost=sum(x != "P" and y == "P" for x, y in zip(a, b)))


def experiment(states):
    parts, labels = corpus()
    questions = flatten(parts.pop("hold"))
    teaching = {q: v for q, v in labels.items() if q not in questions}
    counts, differences, trajectories = {}, {}, []
    for seed in SEEDS:
        variants = dict(full={}, no_meta={"meta": False}, passive={"active": False},
                        failures_only={"failures_only": True})
        learners = {name: learn(parts, teaching, states, seed, **settings) for name, settings in variants.items()}
        full, selected = learners["full"]
        passive = learners["passive"][0]
        # Baselines cannot acquire additional labels. Controls use exactly the
        # first 16 labels or exactly the same 16 labels as the full policy.
        methods = {k: learner.current for k, (learner, _) in learners.items()}
        methods.update(hand=Snapshot(), fixed=Snapshot("near", passive.lessons),
                       all=Snapshot("all", passive.lessons), matched_all=Snapshot("all", full.lessons),
                       matched_near=Snapshot("near", full.lessons))
        marks = {k: score(p, questions, labels, states) for k, p in methods.items()}
        for name, values in marks.items():
            stat = counts.setdefault(name, Counter())
            stat.update(passed=values.count("P"), abstained=values.count("-"), wrong_source=values.count("S"),
                        wrong_extent=values.count("E"), both_wrong=values.count("B"),
                        both_passed=sum(values[i:i+2] == "PP" for i in range(0, len(values), 2)))
            if name != "full":
                d = compare(marks["full"], values)
                d["wins" if d["gained"] > d["lost"] else "losses" if d["lost"] > d["gained"] else "ties"] = 1
                differences.setdefault(name, Counter()).update(d)
        trajectories.append(dict(seed=seed, selected=selected, rounds=full.trace, scores=marks,
                                 comparisons={k: dict(pool_probes=e.probe_count, rehearsal=e.rehearsal_count, chosen=chosen,
                                                      order=[s["order"] for s in e.trace], rule=e.current.rule)
                                              for k, (e, chosen) in learners.items()}))
    return dict(scope="offline_ordered_pair_binding_with_real_local_list_receipts",
                labels_sha256=sha256(DATA.read_bytes()).hexdigest(), model_calls=0, seeds=len(SEEDS),
                unique_holdout=len(questions), labels_per_search=dict(teach=16, validate=24, audit=16),
                per_search_predictions=dict(teach=16, validate=72, audit=32, hold=48),
                scores=counts, versus=differences, trajectories=trajectories)


async def main():
    with TemporaryDirectory() as folder:
        tools = LifeTools(str(Path(folder) / "archive.sqlite3"))
        states = await source_states(tools, "study")
        print(json.dumps(experiment(states), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
