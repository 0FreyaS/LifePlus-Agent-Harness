"""Owner- and mode-scoped journal of confirmed choices, independent of model memory."""
from __future__ import annotations

import json
from hashlib import blake2b
import secrets

from ..freshness import expired, utcnow
from ..persistence import Database
from .features import ACTIONS, signals
from .journal import MAX_HISTORY, RETENTION_DAYS, compact, cutoff
from .policy import MIN_SUPPORT, VALIDATION_WINS, Choice, Policy
from .selection import confirmed_choice, same_value
from .venue_evidence import with_consensus

TOOLS = {"music": "search_music", "navigation": "maps_search", "local_life": "maps_local_search"}


def _verified_list(result, mode, domain):
    if not isinstance(result, dict):
        return False
    metadata = result.get("_freshness") or {}
    if not isinstance(metadata, dict) or metadata.get("source") != TOOLS[domain] or expired(metadata):
        return False
    for receipt in (result, result.get("detail_result") or {}, result.get("route_result") or {}):
        if (not isinstance(receipt, dict) or receipt.get("error") or receipt.get("ok", True) is not True
                or receipt.get("requires_clarification")):
            return False
        if mode == "live" and receipt and (receipt.get("simulated") or receipt.get("ok") is not True):
            return False
    items = result.get("items") or []
    if not isinstance(items, list) or len(items) < 2:
        return False
    ids = [item.get("id") for item in items if isinstance(item, dict)]
    return (len(ids) == len(items) and all(isinstance(i, str) and i.strip() for i in ids)
            and len(set(ids)) == len(ids))


async def _preferences(conn, owner, mode):
    cursor = await conn.execute("SELECT * FROM learning_preferences WHERE user_id=? AND mode=?", (owner, mode))
    return await cursor.fetchone()


def _audit_ticket(task_id: str, version: int, pending: tuple[int, str, int], salt: bytes) -> str:
    """Commit before selection without showing the expected index or the matching feature."""
    message = json.dumps([task_id, version, pending], separators=(",", ":")).encode()
    return blake2b(message, key=salt, digest_size=16).hexdigest()


def _signals(task, card, slots, profile, *, combine):
    values = signals(card["domain"], card["candidates"], slots, task["query"], profile["salt"])
    return with_consensus(values) if combine and card["domain"] == "local_life" else values


def _hint_available(policy, profile, task, card):
    """A blind audit can suppress a rule without changing its revision."""
    shown = card["learning"].get("suggestion")
    if not shown or not policy.due:
        return True
    domain = card["domain"]
    # The public card has no raw rule identifier. Test the original offer
    # against active categories only. For places recompute the salted keys
    # instead of hiding every unrelated place with the same display name.
    contexts = [{}]
    if domain == "local_life":
        contexts = [{"category": rule.partition("/")[0]} for rule in policy.active.rules]
    combine = card["learning"].get("venue_version") == 1
    return any(policy.hint(_signals(task, card, slots, profile, combine=combine)) == shown for slots in contexts)


async def _load(conn, scope: tuple[str, str, str]) -> tuple[Policy, list[dict], int]:
    """Rebuild on read so a review of a task or its parent also withdraws dependent versions."""
    cursor = await conn.execute(
        "SELECT j.*,t.session_id,t.status,r.is_bad_case AS bad,p.is_bad_case AS parent_bad "
        "FROM learning_journal j LEFT JOIN tasks t ON t.id=j.task_id AND t.user_id=j.user_id "
        "AND t.mode=j.mode AND t.domain=j.domain "
        "LEFT JOIN task_reviews r ON r.task_id=t.id AND r.user_id=j.user_id "
        "LEFT JOIN task_reviews p ON p.task_id=t.parent_task_id AND p.user_id=j.user_id "
        "WHERE j.user_id=? AND j.mode=? AND j.domain=? AND j.recorded_at>? ORDER BY j.seq DESC LIMIT ?",
        (*scope, cutoff(), MAX_HISTORY))
    policy = Policy(venue_review=scope[2] == "local_life")
    recent, excluded = [], 0
    for row in reversed(await cursor.fetchall()):
        data = json.loads(row["data_json"])
        if row["task_id"] is None:
            policy.rollback(row["seq"], data["rollback"])
            continue
        skipped = row["status"] != "completed" or bool(row["bad"] or row["parent_bad"])
        if skipped:
            excluded += 1
            if row["session_id"]:
                policy.excluded_sessions.add(row["session_id"])
        else:
            policy.observe(Choice(row["seq"], row["session_id"], data["signals"], data["picked"],
                                  data["ticket"], data["version"], data["shown"], data.get("audit_from", 0),
                                  data.get("change_from", 0)))
        recent.append({"seq": row["seq"], "task_id": row["task_id"], "domain": row["domain"],
                       "at": row["recorded_at"], "picked": data["picked"], "shown": data["shown"],
                       "excluded": skipped, "blind_match": policy.checks.get(row["seq"]),
                       **({"partial_check": True} if row["seq"] in policy.partial_checks else {})})
    return policy, recent[-10:][::-1], excluded


async def _append(conn, scope, task_id, data):
    cursor = await conn.execute(
        "INSERT INTO learning_journal(user_id,mode,domain,task_id,recorded_at,data_json) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(task_id) DO NOTHING",
        (*scope, task_id, utcnow().isoformat(), json.dumps(data, separators=(",", ":"))))
    if not cursor.rowcount:
        return None
    await compact(conn, scope, planner=False)
    return cursor.lastrowid


def _eligible(task, state, profile):
    """A replay uses a previous task's thread. A paused/restarted profile rejects in-flight work."""
    return (profile and profile["enabled"] and task["created_at"] >= profile["enabled_since"]
            and task["thread_id"] == task["session_id"] + ":" + task["id"]
            and state.get("user_id") == task["user_id"] and state.get("task_id") == task["id"]
            and state.get("session_id") == task["session_id"] and state.get("mode") == task["mode"]
            and state.get("domain") in ACTIONS and ACTIONS[state["domain"]] == state.get("action"))


class LearningStore:
    def __init__(self, db: Database):
        self.db = db

    async def configure(self, owner: str, mode: str, enabled: bool):
        await self.db.execute(
            "INSERT INTO learning_preferences(user_id,mode,enabled,enabled_since,salt) VALUES(?,?,?,?,?) "
            "ON CONFLICT(user_id,mode) DO UPDATE SET enabled=excluded.enabled,enabled_since=excluded.enabled_since "
            "WHERE learning_preferences.enabled!=excluded.enabled",
            (owner, mode, int(enabled), utcnow().isoformat(), secrets.token_bytes(32)))

    async def clear(self, owner: str, mode: str):
        async with self.db.transaction(write=True) as conn:
            await conn.execute("DELETE FROM learning_journal WHERE user_id=? AND mode=?", (owner, mode))
            await conn.execute("DELETE FROM learning_preferences WHERE user_id=? AND mode=?", (owner, mode))
            # Preserve the business card, task links and continuous SSE cursor, but
            # remove stored hypotheses and suggestions, including forwarded child events.
            await conn.execute(
                "UPDATE tasks SET interrupt_json=json_remove(interrupt_json,'$.learning') "
                "WHERE user_id=? AND mode=? AND json_type(interrupt_json,'$.learning') IS NOT NULL",
                (owner, mode))
            await conn.execute(
                "UPDATE events SET data_json=CASE WHEN type='learning.observed' "
                "THEN json_set(json_remove(data_json,'$.changes','$.version','$.choice_seq','$.seq'),"
                "'$.cleared',json('true')) ELSE json_remove(data_json,'$.learning') END "
                "WHERE type IN ('interrupt.required','subtask.interrupt.required','learning.observed') "
                "AND task_id IN (SELECT id FROM tasks WHERE user_id=? AND mode=?)", (owner, mode))

    async def filter_pending(self, tasks: list[dict]) -> None:
        """Never redisplay hints revoked since the card was issued. Keep the choice actionable."""
        cache = {}
        for task in tasks:
            card = task.get("interrupt") or {}
            offer = card.get("learning")
            if not offer:
                continue
            scope = task["user_id"], task["mode"], card.get("domain")
            try:
                if scope not in cache:
                    async with self.db.transaction() as conn:
                        profile = await _preferences(conn, *scope[:2])
                        policy, _, _ = await _load(conn, scope)
                        cache[scope] = profile, policy
                profile, policy = cache[scope]
                keep = (profile and profile["enabled"] and task["created_at"] >= profile["enabled_since"]
                        and offer["version"] == policy.active.seq and not card["expired"]
                        and _hint_available(policy, profile, task, card))
            except Exception:
                keep = False
            if not keep:
                card.pop("learning", None)
                task["interrupt_json"] = json.dumps({k: v for k, v in card.items() if k != "expired"},
                                                    ensure_ascii=False)

    async def summary(self, owner: str, mode: str) -> dict:
        async with self.db.transaction() as conn:
            profile = await _preferences(conn, owner, mode)
            domains, recent = {}, []
            for domain in ACTIONS:
                policy, rows, excluded = await _load(conn, (owner, mode, domain))
                domains[domain] = {**policy.summary(), "excluded": excluded}
                recent.extend(rows)
            return {"mode": mode, "enabled": bool(profile and profile["enabled"]), "domains": domains,
                    "recent": sorted(recent, key=lambda row: -row["seq"])[:10],
                    "max_history": MAX_HISTORY, "retention_days": RETENTION_DAYS,
                    "min_support": MIN_SUPPORT, "validation_wins": VALIDATION_WINS}

    async def rollback(self, owner: str, mode: str, domain: str, version: int) -> bool:
        scope = (owner, mode, domain)
        async with self.db.transaction(write=True) as conn:
            policy, _, _ = await _load(conn, scope)
            if not version or policy.active.seq != version:
                return False
            await _append(conn, scope, None, {"rollback": version})
            return True

    async def offer(self, task: dict, state: dict, card: dict) -> dict | None:
        """Annotate a fresh, immutable list. No prediction is fed into the model or resume protocol."""
        domain = state.get("domain")
        if (card.get("kind") != "selection" or card.get("field") or domain not in ACTIONS
                or card.get("domain") != domain or expired(card)):
            return None
        receipt = state.get("tool_result") or {}
        if not _verified_list(receipt, task["mode"], domain) or not same_value(
                card.get("candidates"), receipt.get("items")):
            return None
        async with self.db.transaction() as conn:
            profile = await _preferences(conn, task["user_id"], task["mode"])
            if not _eligible(task, state, profile):
                return None
            features = _signals(task, card, state.get("slots", {}), profile, combine=True)
            if not features:
                return None
            policy, _, _ = await _load(conn, (task["user_id"], task["mode"], domain))
            offer = {"version": policy.active.seq, "ticket": policy.trial.token if policy.trial else "",
                     "suggestion": policy.hint(features)}
            if domain == "local_life":
                offer["venue_version"] = 1
            pending = policy.audit(features, task["session_id"])
            if pending:
                offer["audit"] = _audit_ticket(task["id"], policy.active.seq, pending, profile["salt"])
            if change := policy.change_from(features):
                offer["change_from"] = change
            return offer

    async def record(self, task: dict, state: dict) -> dict | None:
        """Observe only a validated, human-selected card after its leaf task actually completed."""
        verified = state.get("execution_verification") or {}
        domain = state.get("domain")
        if (state.get("status") != "completed" or domain not in ACTIONS
                or verified.get("contract_valid") is not True or verified.get("positive_result") is not True
                or "selected_candidate" not in verified.get("evidence", [])):
            return None
        scope = (task["user_id"], task["mode"], domain)
        async with self.db.transaction(write=True) as conn:
            profile = await _preferences(conn, *scope[:2])
            if not _eligible(task, state, profile):
                return None
            # The only ticket trusted here is the one the host issued before the choice.
            cursor = await conn.execute(
                "SELECT e.seq,e.data_json FROM events e JOIN tasks t ON t.id=e.task_id "
                "WHERE t.id=? AND t.user_id=? AND t.mode=? AND t.domain=? AND t.status='completed' "
                "AND t.session_id=? AND t.thread_id=? AND t.query=? "
                "AND e.type='interrupt.required' AND json_extract(e.data_json,'$.kind')='selection' "
                "AND json_extract(e.data_json,'$.field') IS NULL ORDER BY e.seq DESC LIMIT 1",
                (task["id"], *scope, task["session_id"], task["thread_id"], task["query"]))
            row = await cursor.fetchone()
            card = json.loads(row["data_json"]) if row else {}
            offer = card.get("learning")
            if not offer or card.get("domain") != domain or card["issued_at"] < profile["enabled_since"]:
                return None
            items = card["candidates"]
            slots = state.get("slots", {})
            choice = slots.get("selection")
            result = state["tool_result"]
            original = items[choice - 1] if type(choice) is int and 1 <= choice <= len(items) else None
            if (not original or not _verified_list(result, task["mode"], domain)
                    or not await confirmed_choice(conn, task["id"], row["seq"], card, state, TOOLS[domain])):
                return None
            # Older cards did not propose a composite condition. Never add
            # it retrospectively, including when resuming across an upgrade.
            features = _signals(task, card, slots, profile, combine=offer.get("venue_version") == 1)
            if not features:
                return None
            data = {"picked": choice, "signals": features, "ticket": offer["ticket"],
                    "version": offer["version"], "shown": (offer.get("suggestion") or {}).get("index")}
            if offer.get("change_from"):
                data["change_from"] = offer["change_from"]
            if offer.get("audit") and not offer.get("suggestion"):
                policy, _, _ = await _load(conn, scope)
                pending = policy.audit(features, task["session_id"])
                if (pending and policy.active.seq == offer["version"] and
                        _audit_ticket(task["id"], policy.active.seq, pending, profile["salt"]) == offer["audit"]):
                    data["audit_from"] = pending[0]
            seq = await _append(conn, scope, task["id"], data)
            if not seq:
                return None
            policy, _, _ = await _load(conn, scope)
            return {"domain": domain, "choice_seq": seq, "version": policy.active.seq,
                    "changes": [item for item in policy.history if item["seq"] == seq]}
