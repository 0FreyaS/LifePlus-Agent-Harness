"""One new V2 protocol in the same physical journal. Old rows are never updated."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import asdict, dataclass
import argparse
import json
from hashlib import sha256
from itertools import chain
from pathlib import Path
import sqlite3
from time import monotonic

from car_agent.task_planning import GoalPlan
from .memory_cases import Case
from .memory_replay import CODES
from .openai_meter import LIMIT, NANO, RATES, StopRun, client, payload, reserve, send
from .panel_cases import tasks
from .panel_policy import ARMS, Portfolio, develop

MODELS = tuple(RATES)
WIDTH = 4
WAVES = 20
MAX_TOTAL = 22_650_000_000
MAX_INCREMENT = 6_240_000_000


def protocol():
    root = Path(__file__).resolve().parents[1]
    files = ["evaluations/" + name + ".py" for name in
             ("panel_cases", "panel_policy", "panel_run", "memory_cases", "memory_semantics",
              "memory_policy", "memory_replay", "openai_meter")]
    files += ["src/car_agent/" + name + ".py" for name in
              ("bindings", "task_planning", "intent_schema", "domain_understanding", "route_geometry", "freshness")]
    files.append("docs/learning-panel-protocol.md")
    return {f: sha256((root/f).read_bytes()).hexdigest() for f in files}


@dataclass(frozen=True)
class Trial:
    case: Case
    model: str
    arm: str
    body: dict

    @property
    def key(self):
        return f"{self.model}/{self.case.key}/{self.arm}"

    @property
    def digest(self):
        return sha256(json.dumps(self.body, sort_keys=True).encode()).hexdigest()


def trials(index, portfolios):
    for i, case in enumerate(tasks(index)):
        arms = ARMS if index >= 2 else ("base",)
        rotation = (i + index) % len(arms)
        for arm in arms[rotation:] + arms[:rotation]:
            for model in MODELS[::1 if (i + index) % 2 == 0 else -1]:
                messages = portfolios[model].messages(arm, case.request)
                yield Trial(case, model, arm, payload(model, messages))


def scores(db, split, model):
    result = {}
    for key, label in db.execute("SELECT id,mark FROM panel_calls WHERE id GLOB ?", (f"{model}/{split}/*",)):
        if label is None:
            raise StopRun("Unresolved panel reservation")
        _, tail = key.split("/", 1)
        case, arm = tail.rsplit("/", 1)
        result.setdefault(case, {})[arm] = label
    return result


def prior(db):
    total, done, low, high = db.execute(
        "SELECT count(*),count(data),sum(low),sum(high) FROM calls").fetchone()
    if not total or done != total or not 0 < low <= high < MAX_TOTAL:
        raise StopRun("Incompatible or unsettled previous phase")
    return total, low, high


def totals(db):
    return db.execute("SELECT count(*),count(*)-count(mark),coalesce(sum(low),0),coalesce(sum(high),0) "
                      "FROM panel_calls").fetchone()


def initialize(path, *, expected, resume):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if prior(db) != expected:
                raise StopRun("Previous ledger changed")
            spec = json.dumps(dict(prior=expected, source=protocol(), models=MODELS, prices=RATES,
                                   width=WIDTH, limit=LIMIT, waves=WAVES, total=MAX_TOTAL,
                                   incremental=MAX_INCREMENT), sort_keys=True)
            db.execute("CREATE TABLE IF NOT EXISTS panel_protocol (spec TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS panel_calls (id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL, "
                       "low INTEGER NOT NULL, high INTEGER NOT NULL, mark TEXT, usage TEXT, assessment TEXT, "
                       "answer_digest TEXT, wave TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS panel_freeze (model TEXT PRIMARY KEY, routes TEXT NOT NULL)")
            known = db.execute("SELECT spec FROM panel_protocol").fetchall()
            if resume:
                if known != [(spec,)] or totals(db)[1]:
                    raise StopRun("Missing or changed panel protocol, or unresolved usage")
            elif known or totals(db)[0]:
                raise StopRun("Panel already initialized. Explicit resume required.")
            else:
                db.execute("INSERT INTO panel_protocol VALUES(?)", (spec,))
        return db
    except Exception:
        db.close()
        raise


def admit(db, queue, expected):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if prior(db) != expected:
            raise StopRun("Previous ledger changed")
        count, pending, _, high = totals(db)
        if pending:
            raise StopRun("Unsettled panel request")
        wave = []
        for trial in queue:
            if len(wave) >= (WIDTH if count else 1):
                break
            ceiling = reserve(trial.body)
            if high + ceiling > MAX_INCREMENT or expected[2] + high + ceiling > MAX_TOTAL:
                if not wave:
                    raise StopRun("Budget guard")
                break
            if db.execute("SELECT 1 FROM calls WHERE fingerprint=?", (trial.digest,)).fetchone():
                raise StopRun("Repeated earlier prompt")
            wave.append(trial)
            db.execute("INSERT INTO panel_calls(id,fingerprint,low,high,wave) VALUES(?,?,0,?,?)",
                       (trial.key, trial.digest, ceiling, wave[0].key))
            high += ceiling
    return wave


def record(db, folder, trial, usage, raw):
    result = trial.case.assess(raw)
    answer = None
    if result.structure != "invalid":
        # Allow only validated goal fields in private storage. No provider envelope.
        clean = GoalPlan.model_validate_json(raw).model_dump_json()
        if "sk-" not in clean and "Bearer " not in clean:
            digest = sha256(clean.encode()).hexdigest()
            file = folder / (trial.digest + ".json")
            with file.open("xb") as stream:
                stream.write(clean.encode())
            answer = digest
    if not (type(usage["low"]) == type(usage["high"]) == int and 0 <= usage["low"] <= usage["high"]):
        raise StopRun("Invalid usage interval")
    with db:
        updated = db.execute("UPDATE panel_calls SET low=?,high=?,mark=?,usage=?,assessment=?,answer_digest=? "
                             "WHERE id=? AND fingerprint=? AND mark IS NULL AND high>=?",
                             (usage["low"], usage["high"], CODES[result.verdict], json.dumps(usage),
                              json.dumps(asdict(result)), answer, trial.key, trial.digest, usage["high"]))
        if updated.rowcount != 1:
            raise StopRun("Unknown, over-reservation or repeated settlement")


def portfolios_from_seed(db):
    return {model: Portfolio.from_seed(chain(tasks(0), tasks(1)),
                                       {k: v["base"] for k, v in scores(db, "seed", model).items()})
            for model in MODELS}


def freeze(db, portfolios):
    with db:
        db.execute("BEGIN IMMEDIATE")
        for model, bank in portfolios.items():
            grades = {**scores(db, "choose", model), **scores(db, "audit", model)}
            if len(grades) != 240 or any(set(v) != set(ARMS) for v in grades.values()):
                raise StopRun("Incomplete development")
            snapshot = json.dumps(develop(bank, grades), sort_keys=True)
            existing = db.execute("SELECT routes FROM panel_freeze WHERE model=?", (model,)).fetchone()
            if existing is None:
                if db.execute("SELECT 1 FROM panel_calls WHERE id GLOB '*/test/*'").fetchone():
                    raise StopRun("Missing snapshot at first test")
                db.execute("INSERT INTO panel_freeze VALUES (?,?)", (model, snapshot))
            elif existing != (snapshot,):
                raise StopRun("Policy snapshot mismatch")


def run(db, http, folder, expected):
    folder.mkdir(mode=0o700, exist_ok=True)
    prior_rows = deque(db.execute("SELECT id,fingerprint FROM panel_calls ORDER BY rowid"))
    banks = {m: Portfolio(()) for m in MODELS}
    with ThreadPoolExecutor(max_workers=WIDTH) as pool:
        for index in range(WAVES):
            if index == 2:
                banks = portfolios_from_seed(db)
            if index == 14:
                freeze(db, banks)
            queue = deque()
            for job in trials(index, banks):
                if prior_rows:
                    if prior_rows.popleft() != (job.key, job.digest):
                        raise StopRun("Different prompt prefix")
                else:
                    queue.append(job)
            if not queue:
                continue
            started = monotonic()
            while queue:
                wave = admit(db, queue, expected)
                pending = {pool.submit(send, http, j.body): j for j in wave}
                failure = None
                for future in as_completed(pending):
                    try:
                        usage, raw = future.result()
                        record(db, folder, pending[future], usage, raw)
                    except StopRun as error:
                        failure = error
                if failure:
                    raise failure
                for _ in wave:
                    queue.popleft()
            count, _, low, high = totals(db)
            print(f"Group {index+1}/{WAVES} in {monotonic()-started:.1f}s, {count} panel calls, "
                  f"cumulative USD {(expected[1]+low)/NANO:.6f}–{(expected[2]+high)/NANO:.6f}", flush=True)
    if prior_rows:
        raise StopRun("Unexpected last entry")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--prior", type=int, nargs=3, required=True, metavar=("COUNT", "LOW_NANO", "HIGH_NANO"))
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--run-live", required=True, action="store_true")
    args = parser.parse_args()
    expected = tuple(args.prior)
    try:
        with client() as http, closing(initialize(args.journal, expected=expected, resume=args.resume)) as db:
            run(db, http, args.journal.parent / "panel-plans", expected)
    except StopRun as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
