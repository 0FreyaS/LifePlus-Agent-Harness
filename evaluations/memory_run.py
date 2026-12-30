"""Explicit opt-in continuation of the paired synthetic planner campaign."""
import argparse
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .learning_openai import source_digest
from .learning_probes import probes
from .memory_cases import Case
from .memory_policy import Learner, cases
from .openai_meter import Ledger, NANO, RATES, StopRun, client, payload, reserve, send

MODELS = tuple(RATES)
ROUNDS = 12
BLOCKS = 512


def phase_spec():
    root = Path(__file__).resolve().parents[1]
    files = ["evaluations/memory_" + name + ".py" for name in ("cases", "semantics", "policy", "run")]
    files.append("docs/learning-memory.md")
    return json.dumps({f: sha256((root / f).read_bytes()).hexdigest() for f in files}, sort_keys=True)


def expected_ids():
    for index in range(ROUNDS):
        for split, probe in probes(index):
            for phase in (("fit",) if split == "fit" else ("test", "clean")):
                for model in MODELS:
                    yield f"{model}/{index}/{phase}/{probe.key}"


def continuation(path, resume):
    if not path.is_file():
        raise ValueError("Missing paired journal")
    with closing(sqlite3.connect(path)) as db:
        config = json.loads(db.execute("SELECT spec FROM run").fetchone()[0])
    for key in ("rates", "limit"):
        config.pop(key)
    if (config["models"] != list(MODELS) or config["source"] != source_digest()
            or not 0 < config["target"] <= config["cap"] <= 18 * NANO):
        raise ValueError("Incompatible paired campaign")
    ledger = Ledger(path, config, resume=True)
    db = ledger.db
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            ids = [r[0] for r in db.execute("SELECT id FROM calls ORDER BY rowid")]
            required = list(expected_ids())
            if (ids[:len(required)] != required or ledger.totals()[2]
                    or any(not k.startswith("memory/") for k in ids[len(required):])):
                raise StopRun("Incomplete, unsettled or unexpected prior phase")
            db.execute("CREATE TABLE IF NOT EXISTS memory_protocol (spec TEXT NOT NULL)")
            saved = db.execute("SELECT spec FROM memory_protocol").fetchall()
            spec = phase_spec()
            if resume:
                if saved != [(spec,)]:
                    raise StopRun("Missing or changed memory protocol")
            elif saved or len(ids) != len(required):
                raise StopRun("Existing memory run requires explicit resume")
            else:
                db.execute("INSERT INTO memory_protocol VALUES(?)", (spec,))
    except Exception:
        ledger.close()
        raise
    return ledger, config["target"]


@dataclass(frozen=True)
class Job:
    key: str
    body: dict
    case: Case
    arms: list[str]
    fingerprint: str
    maximum: int


def jobs(model, case, policies, offset):
    groups = {}
    for arm, policy in policies.items():
        key = json.dumps(policy.messages(case.request), ensure_ascii=False)
        groups.setdefault(key, []).append(arm)
    messages = list(groups)
    shift = offset % len(messages)
    for msg in messages[shift:] + messages[:shift]:
        arms = groups[msg]
        body = payload(model, json.loads(msg))
        digest = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        key = f"memory/{model}/{case.key}/{arms[0]}"
        yield Job(key, body, case, arms, digest, reserve(body))


def train(observe, *, progress=False):
    """Use the same ordered examples, sharing and gate for live and replay."""
    learners = {m: Learner() for m in MODELS}
    for index in range(3):
        for split in ("teach", "check"):
            results = {m: {} for m in MODELS}
            for i, case in enumerate(cases(split, index)):
                for model in MODELS[::1 if (index + i) % 2 == 0 else -1]:
                    learner = learners[model]
                    policies = {"current": learner.current, **learner.proposals}
                    for job in jobs(model, case, policies, i + index):
                        verdict = observe(job)
                        if verdict in ("unknown", "unobserved"):
                            raise StopRun("Uncertain training label. No policy update.")
                        for arm in job.arms:
                            results[model].setdefault(arm, {})[case.key] = verdict == "pass"
            for model, learner in learners.items():
                if split == "teach":
                    learner.teach(results[model]["current"])
                else:
                    learner.validate(results[model])
                    if progress:
                        print(model, json.dumps(learner.history[-1]), flush=True)
    return {m: learner.freeze() for m, learner in learners.items()}


def final_jobs(policies, index):
    for i, case in enumerate(cases("final", index)):
        for model in MODELS[::1 if (index + i) % 2 == 0 else -1]:
            yield from jobs(model, case, policies[model], i + index)


def campaign(ledger, http, target):
    def observe(job):
        if ledger.totals()[0] >= target:
            raise StopRun("Target reached")
        row = ledger.begin(job.key, job.body)
        if row is None:
            usage, raw = send(http, job.body)
            result = dict(arms=job.arms, verdict=job.case.grade(raw))
            row = ledger.finish(job.key, usage, result)
        if row["score"]["arms"] != job.arms:
            raise StopRun("Arm membership changed")
        return row["score"]["verdict"]

    frozen = train(observe, progress=True)
    for index in range(BLOCKS):
        for job in final_jobs(frozen, index):
            observe(job)
        low, high, _ = ledger.totals()
        print(f"Block {index + 1}: USD {low/NANO:.6f}–{high/NANO:.6f}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", required=True, type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--run-live", required=True, action="store_true")
    args = parser.parse_args()
    try:
        with client() as http:
            ledger, target = continuation(args.journal, args.resume)
            with closing(ledger):
                campaign(ledger, http, target)
    except StopRun as exc:
        if str(exc) not in ("Target reached", "Next maximum cost exceeds remaining budget"):
            raise SystemExit(str(exc)) from None
        print(str(exc))


if __name__ == "__main__":
    main()
