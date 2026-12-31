"""Read-only clause sensitivity on validation and review answers, excluding all holdouts."""
import argparse
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .clause_grader import assess
from .evidence_credit import PANEL, ROOT, bank_for, development
from .memory_replay import CODES
from .panel_policy import ARMS
from .panel_report import saved_plan
from .panel_run import MODELS, protocol, trials

MARKS = ROOT / "39-clause-marks.json"
IDENTITY = "clause/1"
WAVES = range(2, 14)


def collect(path):
    """No bulk audit here. Query only predeclared, locally reconstructed development IDs."""
    grades = development()
    banks = {m: bank_for(rows) for m, rows in grades.items()}
    output = {m: {"observations": 0, "validated": 0, "changes": {}} for m in MODELS}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if json.loads(db.execute("SELECT spec FROM panel_protocol").fetchone()[0])["source"] != protocol():
            raise ValueError("Original panel protocol mismatch")
        for wave in WAVES:
            for trial in trials(wave, banks):
                model, case, arm = trial.model, trial.case, trial.arm
                mark = grades[model][case.key][arm]
                row = db.execute("SELECT mark, fingerprint, answer_digest, assessment FROM panel_calls "
                                 "WHERE id=?", (trial.key,)).fetchone()
                if not row or row[:2] != (mark, trial.digest):
                    raise ValueError("Missing label or modified prompt")
                target = output[model]
                target["observations"] += 1
                raw = saved_plan(path.parent / "panel-plans", trial.digest, row[2])
                if raw is None:
                    if mark != "X":
                        raise ValueError("Missing validated plan")
                    continue
                target["validated"] += 1
                prior = case.assess(raw)
                if asdict(prior) != json.loads(row[3]) or CODES[prior.verdict] != mark:
                    raise ValueError("Cannot reconstruct original judgement")
                updated = assess(case, raw)
                for field in ("structure", "binding_value", "execution"):
                    if getattr(updated, field) != getattr(prior, field):
                        raise ValueError("Non-language evidence changed")
                new = CODES[updated.verdict]
                if new != mark:
                    if mark not in ("S", "P", "U") or new not in ("S", "P", "U"):
                        raise ValueError("Changed a nonsemantic grade")
                    target["changes"].setdefault(case.key, {})[arm] = new
    return dict(protocol=IDENTITY, source=sha256(PANEL.read_bytes()).hexdigest(), models=output)


def decode(data, grades):
    if (set(data) != {"protocol", "source", "models"} or data["protocol"] != IDENTITY
            or data["source"] != sha256(PANEL.read_bytes()).hexdigest() or set(data["models"]) != set(MODELS)):
        raise ValueError("Changed replay source or protocol")
    result = {}
    for model, m in data["models"].items():
        originals = {k: v for k, v in grades[model].items() if k.startswith(("choose/", "audit/"))}
        count = sum(len(x) for x in originals.values())
        invalid = sum(mark == "X" for row in originals.values() for mark in row.values())
        if (set(m) != {"observations", "validated", "changes"} or count != 1200 or
                m["observations"] != count or m["validated"] != count-invalid):
            raise ValueError("Incomplete development archive")
        changes = {}
        for key, updates in m["changes"].items():
            if key not in originals or not updates:
                raise ValueError("Out-of-scope change")
            for arm, new in updates.items():
                old = originals[key].get(arm)
                if arm not in ARMS or new not in ("P", "S", "U") or new == old or old not in ("P", "S", "U"):
                    raise ValueError("Invalid transition")
                changes[key, arm] = new
        result[model] = changes
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    result = collect(parser.parse_args().journal)
    decode(result, development())
    print(json.dumps(result, indent=2, sort_keys=True))
