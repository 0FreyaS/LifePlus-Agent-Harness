"""Reconcile one terminal transport loss *after* the paid process exited.

This is an offline, operator-invoked operation. It never releases money or
resends a request. Only the final split may be censored: missing teaching or
validation evidence must still block freezing. The original ID, fingerprint
and cost interval remain unchanged.
"""
import argparse
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .memory_policy import Learner, cases
from .memory_run import BLOCKS, MODELS, expected_ids, phase_spec, source_digest
from .openai_meter import LIMIT, NANO, RATES, StopRun, payload, reserve


def reconstruct(db, identifier, fingerprint, bound):
    prefix, model, split, index, family, side, arm = identifier.split("/")
    if prefix != "memory" or model not in MODELS or split != "final" or not 0 <= int(index) < BLOCKS:
        raise StopRun("Only frozen final observations may be marked unknown")
    learner = Learner()
    for n in range(3):
        for phase in ("teach", "check"):
            scores = defaultdict(dict)
            pattern = f"memory/{model}/{phase}/{n}/*"
            for key, data in db.execute("SELECT id,data FROM calls WHERE id GLOB ?", (pattern,)):
                row = json.loads(data)
                if row["id"] != key or row["score"]["verdict"] in ("unknown", "unobserved"):
                    raise StopRun("Missing teaching or validation evidence")
                for name in row["score"]["arms"]:
                    item = key.split("/", 2)[2].rsplit("/", 1)[0]
                    if item in scores[name]:
                        raise StopRun("Duplicate feedback")
                    scores[name][item] = row["score"]["verdict"] == "pass"
            if phase == "teach":
                learner.teach(scores["current"])
            else:
                learner.validate(scores)
    case = next((c for c in cases("final", int(index)) if c.key == f"final/{index}/{family}/{side}"), None)
    if not case:
        raise StopRun("Invalid final case")
    arms = []
    for name, policy in learner.freeze().items():
        body = payload(model, policy.messages(case.request))
        if sha256(json.dumps(body, sort_keys=True).encode()).hexdigest() == fingerprint:
            if reserve(body) != bound:
                raise StopRun("Maximum reservation mismatch")
            arms.append(name)
    if not arms or arms[0] != arm:
        raise StopRun("Request fingerprint mismatch")
    return arms


def trailing_request(db, identifier):
    pending = db.execute("SELECT id,fingerprint,low,high FROM calls WHERE data IS NULL").fetchall()
    last = db.execute("SELECT id FROM calls ORDER BY rowid DESC LIMIT 1").fetchone()
    if not pending or not last or any(r[2] != 0 for r in pending):
        raise StopRun("Expected an outstanding reservation")
    keys = {r[0] for r in pending}
    if identifier not in keys:
        raise StopRun("Unknown interruption ID")
    wave = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_waves'").fetchone():
        wave = db.execute("SELECT wave,width,source FROM memory_waves WHERE id=?", last).fetchone()
    if wave:
        from . import memory_parallel

        name, width, source = wave
        if (not 1 <= width <= memory_parallel.MAX_WORKERS
                or source != sha256(Path(memory_parallel.__file__).read_bytes()).hexdigest()):
            raise StopRun("Unrecognized parallel wave")
        tail = db.execute("SELECT id FROM calls ORDER BY rowid DESC LIMIT ?", (width,)).fetchall()
        members = db.execute("SELECT id FROM memory_waves WHERE wave=? AND width=? AND source=?", wave).fetchall()
        if (len(members) != width or set(tail) != set(members) or tail[-1][0] != name
                or not keys.issubset({k for k, in members})):
            raise StopRun("Interrupted requests span multiple waves")
    elif keys != {last[0]}:
        raise StopRun("Expected exactly one matching trailing reservation")
    return next(row for row in pending if row[0] == identifier)


def reconcile(path, identifier, *, confirm_exited=False):
    mode = "rw" if confirm_exited else "ro"
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE" if confirm_exited else "BEGIN")
        config = json.loads(db.execute("SELECT spec FROM run").fetchone()[0])
        rates = json.loads(json.dumps(RATES))
        if (config["source"] != source_digest() or config["rates"] != rates or config["limit"] != LIMIT
                or config["models"] != list(MODELS) or not 0 < config["target"] <= config["cap"] <= 18 * NANO
                or db.execute("SELECT spec FROM memory_protocol").fetchall() != [(phase_spec(),)]):
            raise StopRun("Protocol mismatch")
        first = [k for k, in db.execute("SELECT id FROM calls WHERE id NOT GLOB 'memory/*' ORDER BY rowid")]
        if first != list(expected_ids()):
            raise StopRun("Unexpected initial phase")
        _, fingerprint, _, high = trailing_request(db, identifier)
        arms = reconstruct(db, identifier, fingerprint, high)
        before = db.execute("SELECT sum(low),sum(high) FROM calls").fetchone()
        if before[1] > config["cap"]:
            raise StopRun("Budget mismatch")
        if confirm_exited:
            marker = dict(id=identifier, usage=dict(status="unknown_reserved", low=0, high=high),
                          score=dict(arms=arms, verdict="unobserved"))
            n = db.execute("UPDATE calls SET data=? WHERE id=? AND data IS NULL", (json.dumps(marker), identifier))
            if n.rowcount != 1 or db.execute("SELECT sum(low),sum(high) FROM calls").fetchone() != before:
                raise StopRun("Refusing a change in reserved costs")
        return dict(recorded=confirm_exited, unknown_max_usd=high/NANO, arms=arms,
                    total_range_usd=[v/NANO for v in before])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("identifier")
    parser.add_argument("--confirm-exited", action="store_true",
                        help="Record permanent unknown usage after independently checking the worker has exited")
    args = parser.parse_args()
    print(json.dumps(reconcile(args.journal, args.identifier, confirm_exited=args.confirm_exited)))
