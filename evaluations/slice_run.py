"""Independent confirmation of three local changes. No updates from new outcomes."""
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from . import panel_run as main
from .openai_meter import StopRun, NANO, client, reserve, send
from .panel_refine import refine
from .slice_cases import fresh_slice

LIMIT = 700_000_000
PANELS = (("control", main.MODELS[0]), ("scope", main.MODELS[1]), ("ordinal", main.MODELS[1]))


def rules(db):
    result = {}
    for model in main.MODELS:
        grades = {k: v for split in ("seed", "choose", "audit") for k, v in main.scores(db, split, model).items()}
        result[model] = refine(grades)
    actual = {(topic, model) for model, (_, changes) in result.items() for topic in changes}
    if actual != set(PANELS):
        raise StopRun("No matching frozen candidates")
    return result


def schedule(learned):
    for index in range(12):
        for n, (topic, model) in enumerate(PANELS):
            bank, changes = learned[model]
            for side in range(2):
                case = fresh_slice(topic, index, side)
                allowed = changes[topic]
                pair = (allowed["parent"], allowed["candidate"])
                for arm in pair[::1 if (index+n+side) % 2 == 0 else -1]:
                    body = main.payload(model, bank.messages(arm, case.request))
                    yield main.Trial(case, model, arm, body)


def spec(learned, expected):
    files = ["panel_refine.py", "slice_cases.py", "slice_run.py", "../docs/learning-slice-protocol.md"]
    digests = {name: sha256((Path(__file__).parent/name).read_bytes()).hexdigest() for name in files}
    return json.dumps(dict(policy={m: d for m, (_, d) in learned.items()}, limit=LIMIT,
                           source=digests, previous=expected), sort_keys=True)


def verify(db, expected):
    prior, baseline = expected
    protocol = json.loads(db.execute("SELECT spec FROM panel_protocol").fetchone()[0])
    if (protocol["source"] != main.protocol() or main.prior(db) != prior or list(prior) != protocol["prior"]
            or db.execute("SELECT count(*),count(mark),sum(low),sum(high) FROM panel_calls "
                          "WHERE id NOT GLOB '*/slice/*'").fetchone() != (3680, 3680, *baseline)):
        raise StopRun("Different or unfinished V2 panel")
    return rules(db)


def execute(db, folder, http, expected):
    with db:
        db.execute("BEGIN IMMEDIATE")
        learned = verify(db, expected)
        if db.execute("SELECT 1 FROM panel_calls WHERE id GLOB '*/slice/*'").fetchone():
            raise StopRun("Do not repeat the independent test")
        db.execute("CREATE TABLE slice_protocol(spec TEXT NOT NULL)")
        db.execute("INSERT INTO slice_protocol VALUES (?)", (spec(learned, expected),))
    queue = deque(schedule(learned))
    if len(queue) != 144 or len({t.digest for t in queue}) != len(queue):
        raise StopRun("Unexpected size or repeated prompt")
    old = {row[0] for row in db.execute("SELECT fingerprint FROM panel_calls UNION SELECT fingerprint FROM calls")}
    if any(t.digest in old for t in queue):
        raise StopRun("Duplicate of a prior request")
    prior, baseline = expected
    with ThreadPoolExecutor(max_workers=main.WIDTH) as pool:
        while queue:
            # One writer. Preserve both earlier ceilings plus the additional sublimit.
            count, pending, _, high = main.totals(db)
            remaining = LIMIT - (high - baseline[1])
            batch = []
            for t in queue:
                amount = reserve(t.body)
                if len(batch) == main.WIDTH or amount > remaining:
                    break
                batch.append(t)
                remaining -= amount
            if not batch or pending or count != 3680 + 144 - len(queue):
                raise StopRun("Independent budget or prefix guard")
            wave = main.admit(db, batch, prior)
            jobs = {pool.submit(send, http, t.body): t for t in wave}
            failure = None
            for future in as_completed(jobs):
                try:
                    usage, raw = future.result()
                    main.record(db, folder, jobs[future], usage, raw)
                except StopRun as exc:
                    failure = exc
            if failure:
                raise failure
            for _ in wave:
                queue.popleft()
            if len(queue) % 12 == 0:
                print(f"{144-len(queue)} observations, cumulative upper USD "
                      f"{(prior[-1]+main.totals(db)[3])/NANO:.6f}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", required=True, type=Path)
    parser.add_argument("--run-live", required=True, action="store_true")
    args = parser.parse_args()
    expected = ((15508, 16351191360, 16408466360), (4398694140, 4398694140))
    with client() as http, closing(main.initialize(args.journal, expected=expected[0], resume=True)) as db:
        execute(db, args.journal.parent/"panel-plans", http, expected)
