"""Re-evaluate attribution on observed development plans, never using test labels."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
from itertools import chain
import json
from pathlib import Path
import sqlite3

from car_agent.learning.credit import Verdict, compare
from car_agent.task_planning import GoalPlan
from .panel_cases import tasks
from .panel_policy import ARMS, GROUPS, Controller, Portfolio, route, round_inputs
from .panel_report import MODELS, saved_plan
from .panel_run import protocol

ROOT = Path(__file__).parent / "learning"
PANEL = ROOT / "27-panel-v2.json"
CERTIFICATES = ROOT / "31-development-evidence.json"


def development():
    """Read only the training and development portion. Exclude both prior holdouts."""
    cards = json.loads(PANEL.read_text(encoding="utf-8"))
    result = {}
    for model in MODELS:
        rows = {}
        for index, marks in enumerate(cards[model][:14]):
            for pos, question in enumerate(tasks(index)):
                rows[question.key] = {a: scores[pos] for a, scores in marks.items()}
        result[model] = rows
    return result


def confirms_opposite(case, opposite, plan):
    """Ask a narrower question than 'was there a semantic rejection?'

    Keep only the actual target wording in an otherwise host-constructed
    opposite graph. A mismatch elsewhere is not proof of opposite intent.
    """
    original = case.assess(plan.model_dump_json())
    if (original.structure != "pass" or original.semantics != "fail"
            or original.binding_value not in ("pass", "not_applicable")):
        return False
    twin = opposite.gold.model_copy(deep=True)
    target, = [a for a, b in zip(twin.tasks, case.gold.tasks, strict=True) if a.query != b.query]
    actual, = [t for t in plan.tasks if t.domain == target.domain and set(t.bind_slots) == set(target.bind_slots)]
    target.query = actual.query
    return opposite.grade(twin.model_dump_json()) == "pass"


def certify(path):
    """Private plans stay local. Export only IDs of supported semantic counterexamples."""
    grades = development()
    result = {}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if json.loads(db.execute("SELECT spec FROM panel_protocol").fetchone()[0])["source"] != protocol():
            raise ValueError("Panel source changed")
        for model in MODELS:
            verified = []
            total = 0
            for index in range(2, 14):
                batch = list(tasks(index))
                for i, case in enumerate(batch):
                    for arm, grade in grades[model][case.key].items():
                        if grade != "S":
                            continue
                        total += 1
                        key = f"{case.key}/{arm}"
                        rows = db.execute("SELECT fingerprint,answer_digest,mark FROM panel_calls WHERE id=?",
                                          (f"{model}/{key}",)).fetchall()
                        if len(rows) != 1 or rows[0][2] != grade:
                            raise ValueError("Missing or inconsistent private label")
                        raw = saved_plan(path.parent/"panel-plans", *rows[0][:2])
                        if not raw or case.grade(raw) != "semantic":
                            raise ValueError("Cannot reproduce semantic rejection")
                        if confirms_opposite(case, batch[i ^ 1], GoalPlan.model_validate_json(raw)):
                            verified.append(key)
            result[model] = dict(semantic=total, confirmed=sorted(verified))
    return dict(source=sha256(PANEL.read_bytes()).hexdigest(), models=result)


def classify(mark, mode, confirmed=False):
    if mode not in ("binary", "neutral", "corroborated"):
        raise ValueError("Unknown interpretation")
    if mark == "P":
        return Verdict.PASS
    if mark == "T":
        return Verdict.EXECUTION
    if mark not in "XNDQBVSU" or len(mark) != 1:
        raise ValueError("Missing observation")
    if (mode != "binary" and mark == "U") or (mode == "corroborated" and mark == "S" and not confirmed):
        return Verdict.UNCERTAIN
    return Verdict.FAIL


def bank_for(rows):
    return Portfolio.from_seed(chain(tasks(0), tasks(1)),
                               {k: v["base"] for k, v in rows.items() if k.startswith("seed/")})


class EvidenceController(Controller):
    """Same 20 validation/20 audit queries and two-candidate budget as the V2 controller."""

    def update(self, options, audit, read):
        chosen = self.choose(options)
        index = len(self.history)
        keys = {q.key for q in chosen + audit}
        if (len(keys) != 40 or any(not q.key.startswith("choose/") for q in chosen)
                or any(not q.key.startswith("audit/") for q in audit)
                or any(keys.intersection(r["used"]) for r in self.history)):
            raise ValueError("Leaked or repeated feedback")
        transitions = {}
        for group in GROUPS:
            current = self.version[group]
            scores = self.priority[group].copy()
            order = sorted((a for a in ARMS if a != current),
                           key=lambda a: (-scores[a] if self.meta else 0,
                                          (ARMS.index(a)-index-1) % len(ARMS)))[:2]
            valid = [q.key for q in chosen if route(q.text) == group]
            fresh = [q.key for q in audit if route(q.text) == group]
            panel = {a: {k: read(k, a) for k in valid} for a in (current, *order)}
            trials, eligible = {}, []
            for arm in order:
                delta = compare(panel[current], panel[arm])
                past = [row[arm] for row in self.protected[group]
                        if row.get(current) is Verdict.PASS and arm in row]
                forgotten = past.count(Verdict.FAIL)
                unsupported = sum(v in (Verdict.UNCERTAIN, Verdict.EXECUTION) for v in past)
                trials[arm] = dict(**delta.as_dict(), forgotten=forgotten, unsupported=unsupported)
                scores[arm] += delta.credit
                if delta.gained and not (delta.veto or forgotten or unsupported):
                    eligible.append(arm)
            best = max(eligible or order, key=lambda a: trials[a]["credit"])
            a, b = ({k: read(k, arm) for k in fresh} for arm in (current, best))
            check = compare(a, b)
            if self.review:
                scores[best] += check.credit
            rollback = bool(eligible and self.review and (check.veto or not check.comparable))
            after = best if eligible and not rollback else current
            observed = [{arm: marks[k] for arm, marks in panel.items()} for k in valid]
            if self.review:
                observed.extend({current: a[k], best: b[k]} for k in fresh)
            transitions[group] = (dict(parent=current, order=order, proposals=trials, tentative=best,
                                       eligible=bool(eligible), audit=check.as_dict(), rollback=rollback,
                                       selected=after, credit=scores), observed)
        log = {}
        for group, (decision, rows) in transitions.items():
            log[group] = decision
            self.version[group] = decision["selected"]
            self.priority[group] = decision["credit"].copy()
            self.protected[group].extend(r for r in rows if r[decision["selected"]] is Verdict.PASS)
        self.history.append(dict(used=sorted(keys), routes=log))


def fit(rows, confirmed, mode="corroborated", order=(0, 1, 2, 3), **flags):
    if set(rows) != {c.key for i in range(14) for c in tasks(i)}:
        raise ValueError("Only the first 14 waves are eligible")
    if sorted(order) != [0, 1, 2, 3]:
        raise ValueError("Incomplete or repeated curriculum")
    agent = EvidenceController(bank_for(rows), **flags)
    accessed = set()

    def read(key, arm):
        if (key, arm) in accessed or key.startswith(("test/", "seed/")):
            raise ValueError("Invalid exposure")
        accessed.add((key, arm))
        return classify(rows[key][arm], mode, f"{key}/{arm}" in confirmed)

    for wave in order:
        agent.update(*round_inputs(wave), read)
    if len(accessed) != 400:
        raise ValueError("Feedback budget changed")
    return agent.freeze(), agent.history, accessed


def certificates(path=CERTIFICATES):
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["source"] != sha256(PANEL.read_bytes()).hexdigest():
        raise ValueError("Source archive changed")
    return {model: frozenset(row["confirmed"]) for model, row in data["models"].items()}
