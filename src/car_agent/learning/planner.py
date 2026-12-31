"""Local opt-in planner learning. No extra model calls and no user-authored lessons."""
from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import asdict
from hashlib import sha256

from ..freshness import utcnow
from ..persistence import Database
from .audits import AuditBook
from .evolution import Episode, EvolvingRepairs
from .journal import MAX_HISTORY, RETENTION_DAYS, compact, cutoff
from .readback import readback
from .repairs import DEFER, Fault, RepairSpace, repair_space

LOG = logging.getLogger(__name__)
AUDIT_AFTER = 4

# A correction is only a *candidate* at parse time. Join the actual outcome on
# every read so a failed operation, withdrawn approval or review can't teach it.
_EVIDENCE = """
WITH journal AS (
  SELECT * FROM planner_lessons WHERE user_id=? AND namespace=? AND recorded_at>?
  ORDER BY seq DESC LIMIT ?
)
SELECT j.seq,j.task_id,j.data_json,t.session_id,t.status,r.is_bad_case AS bad,
       c.id AS child,c.status AS child_status,cr.is_bad_case AS child_bad,
       EXISTS (SELECT 1 FROM tool_jobs job WHERE c.status='failed' AND job.task_id=c.id
               AND job.status IN ('dead_letter','failed')) AS failed_job,
       (SELECT e.data_json FROM events e WHERE e.task_id=c.id AND e.type='result.verified'
        ORDER BY e.seq DESC LIMIT 1) AS proof
FROM journal j
LEFT JOIN tasks t ON t.id=j.task_id AND t.user_id=j.user_id AND t.mode='live' AND t.parent_task_id IS NULL
LEFT JOIN task_reviews r ON r.task_id=t.id AND r.user_id=j.user_id
LEFT JOIN tasks c ON c.parent_task_id=t.id AND c.user_id=j.user_id AND c.mode=t.mode
LEFT JOIN task_reviews cr ON cr.task_id=c.id AND cr.user_id=j.user_id
ORDER BY j.seq
"""


def _positive(child) -> bool:
    try:
        proof = json.loads(child["proof"] or "{}")
    except (ValueError, TypeError):
        return False
    return (isinstance(proof, dict) and child["child_status"] == "completed"
            and proof.get("scope") == "tool_evidence" and proof.get("contract_valid") is True
            and proof.get("positive_result") is True and isinstance(proof.get("evidence"), list)
            and any(isinstance(v, str) and v.strip() for v in proof["evidence"]))


def _signal(children, data):
    root = children[0]
    if root["bad"] or any(c["child_bad"] for c in children):
        return "bad_case"
    if root["status"] in {"running", "waiting_user", "queued", "blocked"}:
        return "pending"
    if root["status"] in {"partial", "failed"} and any(c["child_status"] == "failed" for c in children):
        failed_job = any(c["child_status"] == "failed" and c["failed_job"] for c in children)
        return "tool_failure" if failed_job else "execution_failed"
    if root["status"] == "cancelled" or any(c["child_status"] == "cancelled" for c in children):
        return "cancelled"
    if root["status"] != "completed" or len(children) != data["goals"] or not all(map(_positive, children)):
        return "unverified"
    if data.get("outside_scope"):
        return "uncertain"
    if data.get("write_proof") == "mismatch":
        return "write_mismatch"
    if "write_proof" in data and data["write_proof"] != "matched":
        return "unverified"
    if data["applied"]:
        return "applied"
    return "counterexample" if data["edit"] == DEFER else "verified_pair"


def _withdraw(engine, seq, data, signal):
    # Preserve the historical replay of pre-attribution records. For new
    # execution failures, revoke exactly as before without inventing a lesson
    # about the prompt or the guard. Human reviews retain their explicit veto.
    prior = engine.credit.copy()
    review = signal == "bad_case"
    reason = signal if signal in {"bad_case", "write_mismatch"} else "execution_failed"
    removed = engine.retire(seq, data["applied"], reason)
    if removed and not review and data.get("feedback_version") == 2:
        engine.credit.update(prior)


async def _profile(conn, scope):
    cursor = await conn.execute(
        "SELECT * FROM planner_learning WHERE user_id=? AND namespace=?", scope)
    return await cursor.fetchone()


async def _rebuild(conn, scope, *, audits=None):
    if audits is None:
        audits = AuditBook()
    cursor = await conn.execute(_EVIDENCE, (*scope, cutoff(), MAX_HISTORY))
    groups = {}
    for row in await cursor.fetchall():
        groups.setdefault(row["seq"], []).append(row)
    engine = EvolvingRepairs()
    counts = {"applied": 0, "excluded": 0, "pending": 0, "verified_applications": 0}
    consecutive: dict[int, int] = {}
    seen_sessions: set[str] = set()
    comparisons = {kind: {"agreed": 0, "conflicted": 0} for kind in ("shadow", "audit")}
    recent = []
    feedback = Counter()
    for seq, children in groups.items():
        root = children[0]
        data = json.loads(root["data_json"])
        if root["task_id"] is None:
            engine.retire(seq, data["rollback"], "manual")
            continue
        # The training archive omits our own edits and pending/withdrawn
        # outcomes. Those conversations are still exposed, never holdouts.
        session = root["session_id"]
        fresh = bool(session) and session not in seen_sessions
        if session:
            seen_sessions.add(session)
        signal = _signal(children, data)
        feedback[signal] += 1
        applied = data["applied"]
        comparison = None
        reviewed = 0
        credit_before = engine.credit.copy()
        state = "excluded"
        if applied:
            counts["applied"] += 1
            consecutive[applied] = consecutive.get(applied, 0) + 1
            if signal in {"bad_case", "execution_failed", "tool_failure", "write_mismatch"}:
                _withdraw(engine, seq, data, signal)
            elif signal == "unverified" and data.get("feedback_version") == 2:
                # Missing or incomplete evidence is not a failed edit. Still
                # require the next matching request to use an independent retry.
                if data.get("audit_version") == 1:
                    audits.require(applied, seq, Fault(**data["fault"]))
                else:
                    consecutive[applied] = AUDIT_AFTER
        if signal == "applied":
            counts["verified_applications"] += 1
            state = "applied"
        elif signal in {"verified_pair", "counterexample"}:
            fault = Fault(**data["fault"])
            hit = engine.lookup(fault)
            forecast = data.get("forecast")
            # Only an independently issued prediction for the original
            # surviving skill can settle an audit. Never backfill predictions
            # for old rows after a review, a rollback or an out-of-order result.
            if fresh and forecast and hit and hit[0] == forecast["version"] and hit[1].edit == forecast["edit"]:
                outcome = "agreed" if forecast["edit"] == data["edit"] else "conflicted"
                comparisons[forecast["kind"]][outcome] += 1
                comparison = {**forecast, "outcome": outcome}
                consecutive[hit[0]] = 0
                if outcome == "agreed":
                    reviewed = audits.settle(hit[0], fault, data.get("audit_targets"))
            # Empty tickets can supply counterexamples but never earn validation credit.
            engine.observe(Episode(seq, session, fault, data["edit"], data["ticket"] if fresh else ""))
            state = signal
        elif signal == "pending":
            counts["pending"] += 1
            state = "pending"
        else:
            counts["excluded"] += 1
        delta = {k: v - credit_before[k] for k, v in engine.credit.items() if v != credit_before[k]}
        recent.append({"seq": seq, "task_id": root["task_id"], "state": state, "edit": data["edit"],
                       "comparison": comparison, "signal": signal, "credit_delta": delta, "reviewed": reviewed})
    return engine, {**counts, "feedback": dict(feedback), "recent": recent[-10:][::-1], "audit_after": AUDIT_AFTER,
                    "comparisons": comparisons,
                    "proof_gaps": audits.summary(v for v, _ in engine.skills),
                    "due": [v for v, _ in engine.skills if v in audits.open or consecutive.get(v, 0) >= AUDIT_AFTER]}


async def _append(conn, scope, task_id, data):
    row = await conn.execute(
        "INSERT INTO planner_lessons(user_id,namespace,task_id,recorded_at,data_json) VALUES(?,?,?,?,?) "
        "ON CONFLICT(task_id) DO NOTHING",
        (*scope, task_id, utcnow().isoformat(), json.dumps(data, separators=(",", ":"))))
    if not row.rowcount:
        return False
    await compact(conn, scope, planner=True)
    return True


class PlannerLearning:
    def __init__(self, db: Database, settings):
        self.db = db
        # Changing providers, models or planner profiles starts with a clean slate.
        source = ("binding-v1", settings.model_base_url, settings.planner_model_name or settings.model_name,
                  settings.planner_variant, settings.model_thinking)
        self.namespace = sha256(repr(source).encode()).hexdigest()[:24]

    async def configure(self, owner, state):
        if state not in {"off", "shadow", "assist"}:
            raise ValueError("Unknown recovery mode")
        scope = owner, self.namespace
        async with self.db.transaction(write=True) as conn:
            previous = await _profile(conn, scope)
            if previous and previous["state"] == state:
                return
            # An approval that crosses a consent boundary must not create a new label.
            await conn.execute(
                "DELETE FROM planner_lessons WHERE user_id=? AND namespace=? AND task_id IN "
                "(SELECT id FROM tasks WHERE user_id=? AND status IN ('queued','running','waiting_user','blocked'))",
                (*scope, owner))
            await conn.execute(
                "INSERT INTO planner_learning VALUES(?,?,?,?) ON CONFLICT(user_id,namespace) DO UPDATE SET "
                "state=excluded.state,enabled_since=excluded.enabled_since",
                (*scope, state, utcnow().isoformat()))

    async def clear(self, owner):
        async with self.db.transaction(write=True) as conn:
            await conn.execute("DELETE FROM planner_lessons WHERE user_id=?", (owner,))
            await conn.execute("DELETE FROM planner_learning WHERE user_id=?", (owner,))
            await conn.execute(
                "UPDATE events SET data_json='{\"cleared\":true}' WHERE type IN "
                "('learning.planner.repaired','learning.planner.paired','learning.planner.outside_scope') AND task_id IN "
                "(SELECT id FROM tasks WHERE user_id=? AND mode='live')", (owner,))

    async def rollback(self, owner, version):
        scope = (owner, self.namespace)
        async with self.db.transaction(write=True) as conn:
            engine, _ = await _rebuild(conn, scope)
            if not version or engine.version != version:
                return False
            return await _append(conn, scope, None, {"rollback": version})

    async def summary(self, owner):
        scope = (owner, self.namespace)
        async with self.db.transaction() as conn:
            profile = await _profile(conn, scope)
            engine, stats = await _rebuild(conn, scope)
            return {"state": profile["state"] if profile else "off", "max_history": MAX_HISTORY,
                    "retention_days": RETENTION_DAYS, **engine.summary(), **stats}

    async def attest_write(self, task, state):
        """Capture proof at completion, before the parent can claim success.

        Missing proof is already the default, so a database or decoding
        failure cannot confer credit or invalidate an existing business write.
        """
        if (task.get("mode") != "live" or not task.get("parent_task_id")
                or state.get("action") != "save_itinerary"):
            return
        try:
            scope = (task["user_id"], self.namespace, task["parent_task_id"])
            async with self.db.transaction(write=True) as conn:
                cursor = await conn.execute(
                    "SELECT seq,data_json FROM planner_lessons WHERE user_id=? AND namespace=? AND task_id=?",
                    scope)
                row = await cursor.fetchone()
                if not row:
                    return
                data = json.loads(row["data_json"])
                if data.get("write_proof") != "pending":
                    return
                data["write_proof"] = await readback(conn, task, state)
                await conn.execute("UPDATE planner_lessons SET data_json=? WHERE seq=? AND user_id=? "
                                   "AND namespace=? AND task_id=?",
                                   (json.dumps(data, separators=(",", ":")), row["seq"], *scope))
        except Exception as exc:
            LOG.warning("Planner write proof unavailable (%s)", type(exc).__name__)

    def attempt(self, owner, task_id):
        return RecoveryAttempt(self.db, (owner, self.namespace), task_id)


class RecoveryAttempt:
    """One request, one prospective ticket. The model never sees the journal."""
    def __init__(self, db, scope, task_id):
        self.db, self.scope, self.task_id = db, scope, task_id
        self.space: RepairSpace | None = None
        self.ticket = ""
        self.since = ""
        self.request = ""
        self.forecast = None
        self.audit_targets = ()

    async def _eligible(self, conn):
        profile = await _profile(conn, self.scope)
        if not profile or profile["state"] == "off":
            return None
        cursor = await conn.execute(
            "SELECT query FROM tasks WHERE id=? AND user_id=? AND mode='live' AND parent_task_id IS NULL "
            "AND created_at>=? AND status IN ('queued','running')",
            (self.task_id, self.scope[0], profile["enabled_since"]))
        task = await cursor.fetchone()
        if task:
            self.request = task["query"]
            return profile
        return None

    async def _stage(self, conn, edit, applied, *, outside_scope=False):
        return await _append(conn, self.scope, self.task_id, {
            "feedback_version": 2, "audit_version": 1,
            "audit_targets": self.audit_targets if self.forecast and not outside_scope else (),
            **({"write_proof": "pending"} if self.space.fault.consumer == "planning" and not outside_scope else {}),
            "fault": asdict(self.space.fault), "edit": edit, "ticket": "" if outside_scope else self.ticket,
            "applied": applied, "goals": len(next(iter(self.space.alternatives.values())).tasks),
            "forecast": None if outside_scope else self.forecast, "outside_scope": outside_scope,
        })

    async def invalid(self, raw):
        """Try a verified edit once. On any doubt keep the independent model retry."""
        try:
            async with self.db.transaction(write=True) as conn:
                profile = await self._eligible(conn)
                if not profile:
                    return None
                self.space = repair_space(raw)
                if not self.space:
                    return None
                self.since = profile["enabled_since"]
                audits = AuditBook()
                engine, stats = await _rebuild(conn, self.scope, audits=audits)
                self.ticket = engine.ticket(self.space.fault)
                hit = engine.lookup(self.space.fault)
                # Periodic unaided retries check for drift. This reuses the normal
                # retry budget and never rewards the optimizer with its own output.
                if not hit:
                    return None
                version, rule = hit
                plan = self.space.supported(rule.edit)
                if not plan or not self.space.grounded(rule.edit, self.request):
                    return None
                if profile["state"] == "shadow" or version in stats["due"]:
                    self.audit_targets = audits.issue(version, self.space.fault)
                    self.forecast = {"version": version, "edit": rule.edit,
                                     "kind": "shadow" if profile["state"] == "shadow" else "audit"}
                    return None
                if not await self._stage(conn, rule.edit, version):
                    return None
            await self.db.publish(self.task_id, "learning.planner.repaired",
                                  {"version": version, "edit": rule.edit, "guard": rule.guard})
            return plan
        except Exception as exc:
            LOG.warning("Planner recovery skipped (%s)", type(exc).__name__)
            self.space = None
            return None

    async def recovered(self, plan):
        if not self.space:
            return
        try:
            edit = self.space.match_retry(plan)
            if not edit or (edit != DEFER and (not self.space.supported(edit)
                                               or not self.space.grounded(edit, self.request))):
                return
            # A different binding is an actionable veto only inside the
            # support of a repair the original user request authorized.
            outside_scope = edit == DEFER and not any(
                self.space.supported(candidate) and self.space.grounded(candidate, self.request)
                for candidate in self.space.alternatives)
            async with self.db.transaction(write=True) as conn:
                profile = await self._eligible(conn)
                if not profile or self.since != profile["enabled_since"]:
                    return
                if not await self._stage(conn, edit, 0, outside_scope=outside_scope):
                    return
            if outside_scope:
                await self.db.publish(self.task_id, "learning.planner.outside_scope", {"eligible": False})
            else:
                await self.db.publish(self.task_id, "learning.planner.paired", {"edit": edit})
        except Exception as exc:
            LOG.warning("Planner feedback skipped (%s)", type(exc).__name__)
