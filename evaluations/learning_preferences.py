"""Paired synthetic choice streams under simulated exposure, noise and preference drift.

See docs/preference-study.md for the protocol. Counterfactuals stay with the
scorer. Policy.observe only receives the choice the simulated user submitted.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from random import Random
from statistics import median

from car_agent.learning.features import signals
from car_agent.learning.policy import Choice, Policy, predict

HALF = 24
SEEDS = 128
CONDITIONS = {"stable": "live", "switch": "remix"}
VERSIONS = {"standard": "", "live": " (Live)", "remix": " (Remix)"}


class NoRelearning(Policy):
    """Hold all previous correct choices fixed across changes in preference."""
    def observe(self, row):
        super().observe(row)
        self.changes.clear()


class AlwaysVisible(NoRelearning):
    """Same gates and rollback. Never withhold a hint to request an audit."""
    def _measure(self, row, rule, current):
        measured = super()._measure(row, rule, current)
        self.due.clear()
        return measured


@dataclass(frozen=True)
class Card:
    seq: int
    signals: dict[str, int]
    unprompted: int
    follows: float


def stream(seed: int, target: str, noise: float) -> list[Card]:
    rng = Random(seed)
    cards = []
    for seq in range(1, HALF * 2 + 1):
        versions = list(VERSIONS)
        rng.shuffle(versions)
        title = f"山间晨雾{seed}-{seq}"
        items = [{"name": title + VERSIONS[version]} for version in versions]
        features = signals("music", items, {}, "搜歌" + title, b"synthetic")
        preferred = "live" if seq <= HALF else target
        # Consume the same draws across noise levels and both halves.
        other = rng.choice([name for name in versions if name != preferred])
        chosen = other if rng.random() < noise else preferred
        cards.append(Card(seq, features, versions.index(chosen) + 1, rng.random()))
    return cards


def play(cards: list[Card], target: str, compliance: float, policy: Policy | None) -> dict:
    score = dict(predicted=0, visible=0, followed=0, conflicting=0, silent=0, confirmed=0,
                 held=False, time_to_retire=None, retained_target=False, target=False)
    for card in cards:
        session = f"independent-{card.seq}"
        features = card.signals
        prediction, _ = predict(policy.active.rules if policy else (), features)
        hint = policy.hint(features) if policy else None
        audit = policy.audit(features, session) if policy else None
        shown = hint["index"] if hint else None
        picked = shown if shown is not None and card.follows < compliance else card.unprompted
        if card.seq > HALF:
            score["predicted"] += int(prediction == card.unprompted)
            if shown is not None:
                score["visible"] += 1
                score["followed"] += int(shown == picked)
                score["conflicting"] += int(shown != card.unprompted)
            if audit:
                score["silent"] += 1
                score["confirmed"] += int(audit[2] == picked)
        if policy is None:
            continue
        policy.observe(Choice(card.seq, session, features, picked, policy.trial.token if policy.trial else "",
                              policy.active.seq, shown, audit[0] if audit else 0,
                              policy.change_from(features)))
        if card.seq == HALF:
            score["held"] = "live" in policy.active.rules
        if (card.seq > HALF and score["held"] and score["time_to_retire"] is None
                and "live" not in policy.active.rules):
            score["time_to_retire"] = card.seq - HALF
    if policy is not None:
        score["target"] = target in policy.active.rules
        score["retained_target"] = score["held"] and score["target"]
    return score


def aggregate(rows: list[dict]) -> dict:
    keys = ("predicted", "visible", "followed", "conflicting", "silent", "confirmed", "held",
            "retained_target", "target")
    times = [r["time_to_retire"] for r in rows if r["time_to_retire"] is not None]
    return {**{key: sum(r[key] for r in rows) for key in keys}, "retired": len(times),
            "median_to_retire": median(times) if times else None}


def run(seeds=SEEDS) -> dict:
    methods = {"first": lambda: None, "always_visible": AlwaysVisible, "periodic_audit": NoRelearning,
               "relearn": Policy}
    rows = []
    for condition, target in CONDITIONS.items():
        for noise in (0, 0.1):
            inputs = [stream(seed, target, noise) for seed in range(seeds)]
            for compliance in (0, 0.5, 1):
                scores = {name: aggregate([play(cards, target, compliance, factory()) for cards in inputs])
                          for name, factory in methods.items()}
                rows.append(dict(condition=condition, noise=noise, compliance=compliance, methods=scores))
    return {"scope": "synthetic_preference_simulation", "model_calls": 0, "tool_calls": 0,
            "seeds_per_condition": seeds, "test_predictions_per_method_per_condition": seeds * HALF,
            "conditions": rows}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
