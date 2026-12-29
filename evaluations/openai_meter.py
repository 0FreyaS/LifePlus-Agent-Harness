"""A bounded, text-only Responses API transport for synthetic planner evaluations.

Amounts are integer nanodollars. Fees are estimates at the published standard
rates, not an account balance. No SDK retries, tools, provider URLs from .env,
model output, API keys, prompts or provider error messages in the run journal.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from time import monotonic

import httpx
from dotenv import dotenv_values

ENDPOINT = "https://api.openai.com/v1/responses"
# Per text token: normal input, read, 30m write, 12h write, output.
# https://developers.openai.com/api/docs/pricing and /guides/prompt-caching
RATES = {"gpt-5.6-luna": (200, 20, 250, 500, 1200), "gpt-6.2-sol": (2000, 100, 2500, 5000, 10000)}
NANO = 10**9
LIMIT = 1536


class StopRun(RuntimeError):
    """Safe status string for the CLI. Never wrap a provider response in this error."""


def amount(value: str) -> int:
    try:
        decimal = Decimal(value)
    except InvalidOperation:
        raise ValueError("Expected a numeric evaluation budget in USD") from None
    if not decimal.is_finite() or not 0 < decimal <= 18 or decimal.as_tuple().exponent < -9:
        raise ValueError("Specify a positive evaluation budget in USD, at most 18")
    return int(decimal * NANO)


def payload(model: str, messages: list[dict]) -> dict:
    if model not in RATES:
        raise ValueError("Model has no reviewed pricing")
    return {"model": model, "input": messages, "store": False, "service_tier": "default",
            "reasoning": {"effort": "low"}, "text": {"format": {"type": "json_object"}},
            "max_output_tokens": LIMIT}


def reserve(body: dict) -> int:
    # Text only, count encoded bytes with a generous envelope instead of
    # assuming a tokenizer ratio. Reserve the highest cache charge on all input.
    size = len(json.dumps(body, ensure_ascii=False).encode()) + 2048
    if size > 32_768:
        raise ValueError("Fixture exceeds the short-context envelope")
    *_, write, output = RATES[body["model"]]
    return size * write + LIMIT * output


def measure(model: str, result: dict) -> dict:
    returned = result.get("model", "")
    if (not re.fullmatch(re.escape(model) + r"(?:-\d{4}-\d{2}-\d{2})?", returned)
            or result.get("service_tier") != "default"):
        raise StopRun("Unexpected model or service tier")
    usage = result["usage"]
    inputs, outputs, total = (usage[k] for k in ("input_tokens", "output_tokens", "total_tokens"))
    detail = usage["input_tokens_details"]
    reads = detail["cached_tokens"]
    writes = detail.get("cache_write_tokens")
    reasons = (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0)
    counts = [inputs, outputs, total, reads, reasons]
    if writes is not None:
        counts.append(writes)
    if (any(type(x) is not int or x < 0 for x in counts) or inputs == 0 or inputs + outputs != total
            or outputs > LIMIT or reasons > outputs or reads + (writes or 0) > inputs):
        raise StopRun("Inconsistent token accounting")
    normal, read, short, long, output = RATES[model]
    base = reads * read + outputs * output  # reasoning is already in output_tokens
    if writes is None:
        low, high = base + (inputs - reads) * normal, base + (inputs - reads) * short
    else:
        ttl = detail.get("cache_write_tokens_details")
        extended = 0  # default requests use 30 minutes
        if ttl is not None:
            brief, extended = ttl["ttl_30m_tokens"], ttl["ttl_12h_tokens"]
            if any(type(n) is not int or n < 0 for n in (brief, extended)) or brief + extended != writes:
                raise StopRun("Inconsistent cache accounting")
        low = high = base + normal * (inputs - reads - writes) + short * (writes - extended) + long * extended
    return {"model": returned, "input": inputs, "output": outputs, "total": total, "reasoning": reasons,
            "cached": reads, "written": writes, "low": low, "high": high}


def client() -> httpx.Client:
    key = os.environ.get("OPENAI_API_KEY") or dotenv_values(".env", interpolate=False).get("OPENAI_API_KEY")
    if not key or not key.strip():
        raise StopRun("OPENAI_API_KEY unavailable. No request sent.")
    if not re.fullmatch(r"[!-~]+", key.strip()):
        raise StopRun("Invalid API key format. No request sent.")
    return httpx.Client(headers={"Authorization": "Bearer " + key.strip()}, timeout=90, follow_redirects=False)


def send(connection: httpx.Client, body: dict):
    try:
        started = monotonic()
        response = connection.post(ENDPOINT, json=body)
        if response.status_code != 200:
            raise StopRun(f"HTTP {response.status_code}. Reservation retained. No retries.")
        result = response.json()
        usage = measure(body["model"], result)
        usage["elapsed_ms"] = round((monotonic() - started) * 1000)
        if result.get("status") not in {"completed", "incomplete"}:
            raise StopRun("Unexpected response status")
        blocks = [b["text"] for item in result.get("output", []) if item.get("type") == "message"
                  for b in item["content"] if b.get("type") == "output_text"]
        return usage, blocks[0] if result["status"] == "completed" and len(blocks) == 1 else ""
    except StopRun:
        raise
    except Exception:
        raise StopRun("Transport or usage failure. Reservation retained. No retries.") from None


class Ledger:
    """Commit the maximum cost before sending. Leave it reserved if interrupted."""

    def __init__(self, file: Path, config: dict, *, resume=False):
        if resume != file.exists():
            raise ValueError("Choose a new journal or explicitly resume the existing one")
        self.db = sqlite3.connect(file, isolation_level="IMMEDIATE")
        self.cap = config["cap"]
        spec = json.dumps({**config, "rates": RATES, "limit": LIMIT}, sort_keys=True)
        if not resume:
            with self.db:
                self.db.execute("CREATE TABLE run (spec TEXT NOT NULL)")
                self.db.execute("CREATE TABLE calls (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, "
                                "low INTEGER NOT NULL, high INTEGER NOT NULL, data TEXT)")
                self.db.execute("INSERT INTO run VALUES(?)", (spec,))
        elif self.db.execute("SELECT spec FROM run").fetchone() != (spec,):
            self.db.close()
            raise ValueError("Run configuration changed")

    def close(self):
        self.db.close()

    def totals(self):
        return self.db.execute("SELECT COALESCE(SUM(low),0), COALESCE(SUM(high),0), COUNT(*)-COUNT(data) "
                               "FROM calls").fetchone()

    def entries(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT data FROM calls WHERE data IS NOT NULL ORDER BY rowid")]

    def begin(self, identifier: str, body: dict):
        bound = reserve(body)
        fingerprint = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT fingerprint, data FROM calls WHERE id=?", (identifier,)).fetchone()
            if row is not None:
                if row[0] != fingerprint:
                    raise StopRun("Fixture changed during resume")
                if not row[1]:
                    raise StopRun("Unsettled request. Reconcile before starting another run.")
                return json.loads(row[1])
            _, maximum, unsettled = self.totals()
            if unsettled:
                raise StopRun("Unsettled request. No more calls allowed.")
            if maximum + bound > self.cap:
                raise StopRun("Next maximum cost exceeds remaining budget")
            self.db.execute("INSERT INTO calls VALUES(?,?,0,?,NULL)", (identifier, fingerprint, bound))
        return None

    def finish(self, identifier: str, usage: dict, score: dict):
        if any(type(usage[k]) is not int for k in ("low", "high")) or not 0 <= usage["low"] <= usage["high"]:
            raise StopRun("Invalid usage cost")
        data = {"id": identifier, "usage": usage, "score": score}
        with self.db:
            count = self.db.execute("UPDATE calls SET low=?,high=?,data=? WHERE id=? AND data IS NULL AND high>=?",
                                    (usage["low"], usage["high"], json.dumps(data), identifier, usage["high"])).rowcount
            if not count:
                raise StopRun("Unknown or already settled request, or cost exceeds reservation")
        return data
