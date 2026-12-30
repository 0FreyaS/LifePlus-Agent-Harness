"""Run only the frozen final split with a single writer and bounded HTTP waves."""
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from .memory_cases import Case
from .memory_policy import Learner, cases
from .memory_run import BLOCKS, MODELS, continuation
from .openai_meter import NANO, StopRun, client, payload, reserve, send

MAX_WORKERS = 4
WAVES = ("CREATE TABLE IF NOT EXISTS memory_waves "
         "(id TEXT PRIMARY KEY, wave TEXT NOT NULL, width INTEGER NOT NULL, source TEXT NOT NULL)")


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


def remaining(ledger):
    """Replay every serial decision and check the exact prior prefix before any new send."""
    stored = deque(ledger.db.execute("SELECT id,fingerprint,data FROM calls "
                                     "WHERE id GLOB 'memory/*' ORDER BY rowid"))

    def previous(job):
        key, digest, raw = stored.popleft()
        if key != job.key or digest != job.fingerprint or raw is None:
            raise StopRun("Different prefix or unresolved request")
        row = json.loads(raw)
        if row["id"] != key or row["score"]["arms"] != job.arms:
            raise StopRun("Different arm membership")
        return row["score"]["verdict"]

    learners = {m: Learner() for m in MODELS}
    for index in range(3):
        for split in ("teach", "check"):
            feedback = {m: {} for m in MODELS}
            for i, case in enumerate(cases(split, index)):
                for model in MODELS[::1 if (i + index) % 2 == 0 else -1]:
                    learner = learners[model]
                    for job in jobs(model, case, {"current": learner.current, **learner.proposals}, i + index):
                        if not stored:
                            raise StopRun("Finish serial validation first")
                        verdict = previous(job)
                        if verdict in ("unknown", "unobserved"):
                            raise StopRun("Missing validation evidence")
                        for arm in job.arms:
                            feedback[model].setdefault(arm, {})[case.key] = verdict == "pass"
            for model, learner in learners.items():
                if split == "teach":
                    learner.teach(feedback[model]["current"])
                else:
                    learner.validate(feedback[model])
    policies = {m: learner.freeze() for m, learner in learners.items()}
    for index in range(BLOCKS):
        pending = deque()
        for i, case in enumerate(cases("final", index)):
            for model in MODELS[::1 if (i + index) % 2 == 0 else -1]:
                for job in jobs(model, case, policies[model], i + index):
                    if stored:
                        previous(job)
                    else:
                        pending.append(job)
        if pending:
            yield index, pending
    if stored:
        raise StopRun("Unexpected entries after final block")


def reserve_wave(ledger, queue, target, workers, source):
    """Commit all upper bounds or none. No prior pending call may exist."""
    if not 1 <= workers <= MAX_WORKERS or not 0 < target <= ledger.cap:
        raise ValueError("Invalid scheduling limits")
    with ledger.db as db:
        db.execute("BEGIN IMMEDIATE")
        low, high, outstanding = ledger.totals()
        if outstanding:
            raise StopRun("Unsettled request. No more calls allowed.")
        if low >= target:
            raise StopRun("Target reached")
        wave = []
        for job in queue:
            if len(wave) == workers:
                break
            if high + job.maximum > ledger.cap:
                if wave:
                    break
                raise StopRun("Next maximum cost exceeds remaining budget")
            # A single last call may cross the target, never the hard cap.
            if wave and low + job.maximum > target:
                break
            wave.append(job)
            high += job.maximum
            low += job.maximum
        for job in wave:
            db.execute("INSERT INTO memory_waves VALUES (?,?,?,?)", (job.key, wave[0].key, len(wave), source))
            db.execute("INSERT INTO calls VALUES(?,?,0,?,NULL)", (job.key, job.fingerprint, job.maximum))
    return wave


def campaign(ledger, http, target, workers=MAX_WORKERS):
    source = sha256(Path(__file__).read_bytes()).hexdigest()
    ledger.db.execute(WAVES)
    if ledger.db.execute("SELECT 1 FROM memory_waves WHERE source<>? LIMIT 1", (source,)).fetchone():
        raise StopRun("Parallel scheduler changed")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, queue in remaining(ledger):
            started = monotonic()
            count = len(queue)
            while queue:
                wave = reserve_wave(ledger, queue, target, workers, source)
                pending = {pool.submit(send, http, job.body): job for job in wave}
                failure = None
                for future in as_completed(pending):
                    job = pending[future]
                    try:
                        usage, raw = future.result()
                        score = dict(arms=job.arms, verdict=job.case.grade(raw))
                        ledger.finish(job.key, usage, score)
                    except StopRun as error:
                        failure = error
                if failure:
                    raise failure
                for _ in wave:
                    queue.popleft()
            low, high, _ = ledger.totals()
            print(f"Block {index + 1}: USD {low/NANO:.6f}–{high/NANO:.6f}, "
                  f"{count} requests in {monotonic() - started:.1f}s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", required=True, type=Path)
    parser.add_argument("--run-live", required=True, action="store_true")
    parser.add_argument("--resume", required=True, action="store_true")
    parser.add_argument("--workers", choices=range(1, MAX_WORKERS + 1), default=MAX_WORKERS, type=int)
    args = parser.parse_args()
    try:
        with client() as http:
            ledger, target = continuation(args.journal, True)
            with closing(ledger):
                campaign(ledger, http, target, args.workers)
    except StopRun as exc:
        if str(exc) not in ("Target reached", "Next maximum cost exceeds remaining budget"):
            raise SystemExit(str(exc)) from None
        print(str(exc))
