"""Optional single-use confirmation. One writer, unchanged historical tables, no retry."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .credit_cases import confirm_set
from .evidence_credit import bank_for, certificates, development, fit
from .openai_meter import StopRun, client, payload, reserve, send
from .panel_run import MODELS, Trial, prior, protocol, totals

CAP = 350_000_000
CUMULATIVE = 22_400_000_000
PREVIOUS = ((15508, 16351191360, 16408466360), (3824, 0, 4581938060, 4581938060))


def schedule():
    verified = certificates()
    changes = {}
    for model, table in development().items():
        policies = [fit(table, verified[model], mode, **options)[0] for mode, options in (
            ("binary", {}), ("neutral", {}), ("corroborated", {}), ("corroborated", {"meta": False}))]
        for group in policies[0]:
            choices = tuple(policy[group] for policy in policies)
            if len(set(choices)) > 1:
                changes[model, group] = choices
    model = MODELS[1]
    if changes != {(model, "save"): ("joint", "joint", "base", "base")}:
        raise StopRun("Frozen decision set changed")
    bank = bank_for(development()[model])
    for pos, case in enumerate(confirm_set()):
        for arm in ("joint", "base")[::1 if (pos+pos//2) % 2 == 0 else -1]:
            yield Trial(case, model, arm, payload(model, bank.messages(arm, case.request)))


def spec():
    root = Path(__file__).resolve().parents[1]
    files = ("evaluations/credit_cases.py", "evaluations/evidence_credit.py", "evaluations/credit_confirm.py",
             "evaluations/learning/27-panel-v2.json", "evaluations/learning/31-development-evidence.json",
             "src/car_agent/learning/credit.py", "docs/learning-evidence-protocol.md")
    return json.dumps(dict(previous=PREVIOUS, cap=CAP, total=CUMULATIVE, panel=protocol(),
                           source={f: sha256((root/f).read_bytes()).hexdigest() for f in files}), sort_keys=True)


def check_previous(db):
    if (prior(db), totals(db)) != PREVIOUS:
        raise StopRun("Different or unsettled prior ledger")
    original = json.loads(db.execute("SELECT spec FROM panel_protocol").fetchone()[0])
    if original["source"] != protocol():
        raise StopRun("Original panel protocol changed")


def start(db, trials):
    with db:
        db.execute("BEGIN IMMEDIATE")
        check_previous(db)
        previous = {fp for fp, in db.execute("SELECT fingerprint FROM calls UNION SELECT fingerprint FROM panel_calls")}
        if len(trials) != 32 or len({t.digest for t in trials} - previous) != 32:
            raise StopRun("Unexpected or repeated input")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name IN ('credit_calls','credit_protocol')").fetchone():
            raise StopRun("Single-use experiment already initialized")
        db.execute("CREATE TABLE credit_protocol(spec TEXT NOT NULL)")
        db.execute("INSERT INTO credit_protocol VALUES(?)", (spec(),))
        db.execute("CREATE TABLE credit_calls(id TEXT PRIMARY KEY,fingerprint TEXT UNIQUE NOT NULL,"
                   "low INTEGER NOT NULL, high INTEGER NOT NULL, mark TEXT, usage TEXT, answer_digest TEXT)")


def admit(db, trials, offset):
    with db:
        db.execute("BEGIN IMMEDIATE")
        check_previous(db)
        count, done, high = db.execute("SELECT count(*),count(mark),coalesce(sum(high),0) FROM credit_calls").fetchone()
        if count != offset or count != done:
            raise StopRun("Unexpected position or outstanding request")
        if db.execute("SELECT spec FROM credit_protocol").fetchall() != [(spec(),)]:
            raise StopRun("Confirmation protocol changed")
        wave = []
        for job in trials[offset:offset+(4 if offset else 1)]:
            amount = reserve(job.body)
            if high + amount > CAP or PREVIOUS[0][-1] + PREVIOUS[1][-1] + high + amount > CUMULATIVE:
                break
            db.execute("INSERT INTO credit_calls VALUES(?,?,0,?,NULL,NULL,NULL)", (job.key, job.digest, amount))
            high += amount
            wave.append(job)
        if not wave:
            raise StopRun("Budget guard")
        return wave


def finish(db, directory, job, usage, raw):
    from car_agent.task_planning import GoalPlan
    from .memory_replay import CODES
    low, high = usage["low"], usage["high"]
    if type(low) != int or type(high) != int or not 0 <= low <= high:
        raise StopRun("Usage mismatch")
    mark = CODES[job.case.grade(raw)]
    digest = None
    if mark != "X":
        clean = GoalPlan.model_validate_json(raw).model_dump_json()
        if "sk-" not in clean and "Bearer " not in clean:
            with (directory / (job.digest+".json")).open("xb") as file:
                file.write(clean.encode())
            digest = sha256(clean.encode()).hexdigest()
    with db:
        n = db.execute("UPDATE credit_calls SET low=?,high=?,mark=?,usage=?,answer_digest=? "
                       "WHERE id=? AND fingerprint=? AND mark IS NULL AND high>=?",
                       (low, high, mark, json.dumps(usage), digest, job.key, job.digest, high))
        if n.rowcount != 1:
            raise StopRun("Invalid reservation or repeated settlement")


def run(db, directory, http):
    trials = list(schedule())
    start(db, trials)
    directory.mkdir(mode=0o700, exist_ok=True)
    offset = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        while offset < len(trials):
            wave = admit(db, trials, offset)
            pending = {pool.submit(send, http, t.body): t for t in wave}
            failure = None
            for future in as_completed(pending):
                try:
                    usage, raw = future.result()
                    finish(db, directory, pending[future], usage, raw)
                except StopRun as exc:
                    failure = exc
            if failure:
                raise failure
            offset += len(wave)
            print(f"Completed {offset} of {len(trials)}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-live", required=True, action="store_true")
    parser.add_argument("--journal", required=True, type=Path)
    args = parser.parse_args()
    with client() as http, closing(sqlite3.connect(args.journal.resolve().as_uri()+"?mode=rw", uri=True)) as db:
        run(db, args.journal.parent / "credit-plans", http)
