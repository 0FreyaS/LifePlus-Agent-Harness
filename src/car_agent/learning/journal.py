"""Retention shared by the two independent, replayable learning journals."""
from datetime import timedelta

from ..freshness import utcnow

MAX_HISTORY = 128
KEEP_AFTER_COMPACTION = 96
RETENTION_DAYS = 90


def cutoff() -> str:
    # A moving first row changes the training evidence behind prospective
    # tickets on every read. Expire in weekly cohorts, always within 90 days.
    now = utcnow()
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return (monday - timedelta(days=RETENTION_DAYS - 7)).isoformat()


async def compact(conn, scope, *, planner: bool) -> None:
    # Only constant SQL fragments are interpolated. Owner, model and domain
    # remain bound parameters on every read and delete.
    if planner:
        table, where = "planner_lessons", "user_id=? AND namespace=?"
    else:
        table, where = "learning_journal", "user_id=? AND mode=? AND domain=?"
    await conn.execute(f"DELETE FROM {table} WHERE {where} AND recorded_at<=?", (*scope, cutoff()))
    # Make room for an entire new trial, instead of invalidating the next
    # ticket by evicting its first training observation on every append.
    cursor = await conn.execute(
        f"SELECT seq FROM {table} WHERE {where} ORDER BY seq DESC LIMIT 1 OFFSET ?", (*scope, MAX_HISTORY))
    if await cursor.fetchone():
        await conn.execute(
            f"DELETE FROM {table} WHERE {where} AND seq IN "
            f"(SELECT seq FROM {table} WHERE {where} ORDER BY seq DESC LIMIT -1 OFFSET ?)",
            (*scope, *scope, KEEP_AFTER_COMPACTION))
