"""Project a fresh candidate card to unambiguous, bounded feature → index pairs."""
from __future__ import annotations

import hashlib
import math
import re

ACTIONS = {"music": "music_search", "navigation": "navigation_search", "local_life": "local_search"}
CATEGORIES = {"cafe": "咖啡店", "cinema": "电影院", "restaurant": "餐厅", "ktv": "KTV"}
LABELS = {
    "live": "现场版", "instrumental": "纯音乐或伴奏版", "remix": "混音版",
    "standard": "无特殊版本标记", "distance": "距离最近", "rating": "评分最高", "cost": "人均最低",
    "together": "距离最近、评分最高且人均最低",
}
VERSIONS = {
    "live": re.compile(r"(?<![a-z])live(?![a-z])|现场版|演唱会版", re.I),
    "instrumental": re.compile(r"伴奏|纯音乐|instrumental|off vocal", re.I),
    "remix": re.compile(r"remix|混音版", re.I),
}
EXPLICIT_MUSIC = re.compile(r"live|现场|伴奏|纯音乐|混音|原版|原唱|翻唱|录音室|演唱会|remix|instrumental", re.I)
EXPLICIT_PLACE = re.compile(r"最近|距离优先|评分|高分|人均|便宜|最贵|最低|最远|优先|不要|别选|排除")
MAX_CANDIDATES = 10


def label(rule: str) -> str:
    if rule.startswith("poi/"):
        return "曾反复选择的同一地点"
    category, _, key = rule.rpartition("/")
    return (CATEGORIES[category] + " · " if category else "") + LABELS[key]


def _unique_metric(items: list[dict], key: str, maximum: bool = False) -> int | None:
    values = [item.get(key) for item in items]
    if any(type(v) not in (int, float) or not 0 <= v <= (5 if key == "rating" else 10**9)
           or not math.isfinite(v) for v in values):
        return None
    best = max(values) if maximum else min(values)
    return values.index(best) + 1 if values.count(best) == 1 else None


def signals(domain: str, items: list[dict], slots: dict, query: str, salt: bytes) -> dict[str, int]:
    """Never rank by a fixed list position. Unknown values and ties carry no signal."""
    if (not isinstance(items, list) or not 2 <= len(items) <= MAX_CANDIDATES
            or not all(isinstance(item, dict) and isinstance(item.get("name"), str)
                       and item["name"].strip() for item in items)):
        return {}
    if domain == "music":
        if EXPLICIT_MUSIC.search(query):
            return {}
        versions: dict[str, list[int]] = {}
        for index, item in enumerate(items, 1):
            matches = [kind for kind, pattern in VERSIONS.items() if pattern.search(item["name"][:500])]
            if len(matches) > 1:
                return {}
            versions.setdefault(matches[0] if matches else "standard", []).append(index)
        return {kind: positions[0] for kind, positions in versions.items() if len(positions) == 1}
    if EXPLICIT_PLACE.search(query):
        return {}
    if domain == "local_life":
        category = slots.get("category")
        if category not in CATEGORIES or slots.get("sort_by") or slots.get("min_rating") or slots.get("max_cost"):
            return {}
        metrics = {"rating": _unique_metric(items, "rating", True),
                   "cost": _unique_metric(items, "cost"), "distance": _unique_metric(items, "distance_m")}
        return {f"{category}/{name}": index for name, index in metrics.items() if index is not None}
    if domain == "navigation":
        # A salted identifier is local to one user and mode. Do not persist place names or coordinates.
        keys = []
        for item in items:
            identifier = item.get("id")
            if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 256:
                return {}
            data = (identifier + "\0" + item["name"][:500]).encode()
            keys.append("poi/" + hashlib.blake2b(data, key=salt, digest_size=16).hexdigest())
        if len(set(keys)) == len(items):
            return {key: index for index, key in enumerate(keys, 1)}
    return {}
