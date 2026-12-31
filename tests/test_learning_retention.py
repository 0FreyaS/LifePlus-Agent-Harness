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


async def test_same_broad_rule_must_recheck_weather_and_music_separately(journal):
    from dataclasses import replace
    from car_agent.learning.audits import AuditBook

    scope = ("owner", "review-v3")
    weather = Fault("planning", "content", "result", "weather", "unspecified")
    music = replace(weather, source="music")

    async def add(n, fault, applied=0, forecast=None, targets=(), proof="matched"):
        name = f"record-{n}"
        await task(journal, name)
        for child in ("a", "b"):
            await task(journal, name+child, name)
        engine, _ = await planner._rebuild(journal, scope)
        data = dict(fault=asdict(fault), edit="details", ticket=engine.ticket(fault), goals=2,
                    feedback_version=2, audit_version=1, write_proof=proof, audit_targets=targets,
                    applied=applied, forecast=forecast)
        assert await planner._append(journal, scope, name, data)

    for i in range(1, 5):
        await add(i, weather)
    engine, _ = await planner._rebuild(journal, scope)
    assert engine.lookup(weather) == engine.lookup(music) and engine.version == 4
    await add(5, weather, 4, proof="missing")
    await add(6, music, 4, proof="missing")
    book = AuditBook()
    _, needs = await planner._rebuild(journal, scope, audits=book)
    assert needs["proof_gaps"] == [dict(version=4, unresolved=2, contexts=2)]
    assert book.issue(4, weather) == (5,) and book.issue(4, music) == (6,)
    forecast = dict(version=4, kind="audit", edit="details")
    # Even a malformed target list cannot let one source clear the other.
    await add(7, weather, forecast=forecast, targets=(5, 6))
    _, one_left = await planner._rebuild(journal, scope)
    assert one_left["due"] == [4]
    assert one_left["proof_gaps"] == [dict(version=4, unresolved=1, contexts=1)]
    assert one_left["recent"][0]["reviewed"] == 1
    await add(8, music, forecast=forecast, targets=(6,))
    _, done = await planner._rebuild(journal, scope)
    assert done["due"] == done["proof_gaps"] == [] and done["applied"] == 2
    assert done["verified_applications"] == 0 and done["comparisons"]["audit"]["agreed"] == 2
