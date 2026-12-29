"""Exercise ticket lifetimes using the actual SQLite evidence joins and finite storage."""
import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

import pytest

from car_agent.freshness import utcnow
from car_agent.learning import journal as retention, planner, store
from car_agent.learning.journal import MAX_HISTORY
from car_agent.learning.repairs import Fault
from car_agent.persistence import Database


def test_time_window_is_stable_during_a_week_and_never_exceeds_ninety_days(monkeypatch):
    monday = datetime(2026, 12, 7, tzinfo=timezone.utc)
    cutoffs = []
    for hours in range(0, 14 * 24):
        now = monday + timedelta(hours=hours)
        monkeypatch.setattr(retention, "utcnow", lambda: now)
        at = datetime.fromisoformat(retention.cutoff())
        assert timedelta(days=83) <= now - at <= timedelta(days=90)
        cutoffs.append(at)
    assert len(set(cutoffs)) == 2 and cutoffs[-1] - cutoffs[0] == timedelta(days=7)


@pytest.fixture
async def journal():
    db = Database(":memory:")
    await db.open()
    try:
        async with db.transaction(write=True) as conn:
            yield conn
    finally:
        await db.close()


async def task(conn, name, parent=None):
    now = utcnow().isoformat()
    await conn.execute(
        "INSERT INTO tasks(id,user_id,session_id,mode,domain,status,query,created_at,updated_at,parent_task_id) "
        "VALUES(?,'owner',?,'live','music','completed','test',?,?,?)", (name, parent or name, now, now, parent))
    if parent:
        proof = {"scope": "tool_evidence", "contract_valid": True, "positive_result": True, "evidence": ["receipt"]}
        await conn.execute("INSERT INTO events VALUES(?,1,?,'result.verified',?,?)",
                           (name, "event-" + name, now, json.dumps(proof)))


@pytest.mark.parametrize("kind", ["preferences", "planner"])
async def test_a_full_journal_can_still_validate_new_predictions(journal, kind):
    conn = journal
    preferences = kind == "preferences"
    table = "learning_journal" if preferences else "planner_lessons"
    scope = ("owner", "live", "music") if preferences else ("owner", "namespace")
    append = store._append if preferences else planner._append
    fault = Fault("planning", "content", "result", "weather", "unspecified")
    await append(conn, ("neighbor", *scope[1:]), None, {"rollback": 1})
    versions = []
    for i in range(MAX_HISTORY + 40):
        name = str(i)
        await task(conn, name)
        if preferences:
            policy, _, _ = await store._load(conn, scope)
            versions.append(policy.active.seq)
            data = {"ticket": policy.trial.token if policy.trial else "", "version": policy.active.seq,
                    "signals": {"live": 2}, "picked": 2, "shown": 2 if policy.active.seq else None}
        else:
            engine, _ = await planner._rebuild(conn, scope)
            versions.append(engine.version)
            for j in (1, 2):
                await task(conn, f"{name}-{j}", name)
            data = {"ticket": engine.ticket(fault), "applied": 0, "goals": 2, "edit": "details",
                    "fault": asdict(fault)}
        assert await append(conn, scope, name, data)
        counts = dict(await (await conn.execute(f"SELECT user_id,COUNT(*) FROM {table} GROUP BY user_id")).fetchall())
        assert counts["neighbor"] == 1 and counts["owner"] <= MAX_HISTORY
    assert versions[4]  # two supporting observations and two new sessions
    assert sum(bool(v) for v in versions[MAX_HISTORY:]) >= 30
    assert versions[-1] > MAX_HISTORY  # re-earned with new independent validation
    old = (utcnow() - timedelta(days=store.RETENTION_DAYS + 1)).isoformat()
    await conn.execute(f"UPDATE {table} SET recorded_at=? WHERE user_id='owner'", (old,))
    if preferences:
        assert not (await store._load(conn, scope))[0].active.seq
    else:
        assert not (await planner._rebuild(conn, scope))[0].skills
    await append(conn, scope, None, {"rollback": versions[-1]})
    assert (await (await conn.execute(f"SELECT COUNT(*) FROM {table}")).fetchone())[0] == 2
