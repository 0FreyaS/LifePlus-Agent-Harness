"""Read-only proof that a selection lesson describes the card the host actually served."""
from __future__ import annotations

import json

from ..freshness import expired, parse_time


def same_value(left, right):
    """Keep JSON types and list order. Object key ordering has no meaning."""
    try:
        options = dict(ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
        return json.dumps(left, **options) == json.dumps(right, **options)
    except (TypeError, ValueError, RecursionError):
        return False


async def _job(conn, task_id, tool):
    cursor = await conn.execute(
        "SELECT args_json,result_json FROM tool_jobs WHERE task_id=? AND tool_name=? AND status='completed' "
        "ORDER BY created_at DESC,rowid DESC LIMIT 1", (task_id, tool))
    row = await cursor.fetchone()
    if row is None:
        return {}, {}
    return json.loads(row["args_json"]), json.loads(row["result_json"] or "{}")


async def _answered(conn, task_id, seq, card, domain, picked):
    # A selection may be followed by a separate route clarification. Its
    # answer must not be mistaken for the original candidate choice.
    cursor = await conn.execute(
        "SELECT type,created_at,data_json FROM events WHERE task_id=? AND seq>? AND ("
        "type IN ('user.resumed','interrupt.required') OR "
        "(type='node.completed' AND json_extract(data_json,'$.node')=? "
        "AND json_extract(data_json,'$.status')='selected')) ORDER BY seq LIMIT 2",
        (task_id, seq, domain + ".select"))
    rows = await cursor.fetchall()
    if len(rows) != 2 or rows[0]["type"] != "user.resumed" or rows[1]["type"] != "node.completed":
        return False
    at = parse_time(rows[0]["created_at"])
    response, node = (json.loads(row["data_json"]) for row in rows)
    index = node.get("selection")
    return bool(at and not expired(card, at) and response.get("action") == "answer"
                and type(index) is int and index == picked and "child_task_id" not in node)


async def confirmed_choice(conn, task_id, seq, card, state, tool):
    """Verify the search and any enrichment without storing a second copy of the user's data."""
    domain, slots, result = state["domain"], state["slots"], state["tool_result"]
    picked = slots["selection"]
    if not await _answered(conn, task_id, seq, card, domain, picked):
        return False
    _, search = await _job(conn, task_id, tool)
    items = card["candidates"]
    submitted = {k: v for k, v in result.items() if k not in {"route_result", "detail_result"}}
    if not same_value(search, {**submitted, "items": items}):
        return False
    expected = items
    if domain == "local_life":
        # Only this domain is allowed to enrich the chosen result. Rebuild
        # that merge from the separate place-detail receipt, keeping the
        # distance originally measured relative to the search centre.
        selected = items[picked - 1]
        if slots.get("poi_id") != selected["id"]:
            return False
        args, detail = await _job(conn, task_id, "maps_place_detail")
        if (args.get("poi_id") != selected["id"] or not isinstance(detail, dict) or not detail
                or not same_value(detail, result.get("detail_result"))):
            return False
        item = detail.get("item")
        if item is not None:
            if not isinstance(item, dict) or item.get("id") != selected["id"]:
                return False
            expected = list(items)
            expected[picked - 1] = {**selected, **item, "distance_m": selected.get("distance_m")}
    return same_value(expected, result.get("items"))
