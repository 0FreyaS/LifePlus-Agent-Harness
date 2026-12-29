"""Small deterministic counterfactual lab. Synthetic faults, real host validators, no I/O.

The teacher is a fixture independent of the repair grammar. Test expected
outputs are used only by the scorer after the final learner is frozen.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from functools import lru_cache
from hashlib import sha256
from json import dumps
from random import Random

from pydantic import ValidationError

from ..bindings import resolve_binding
from ..execution_verification import verify_execution
from ..task_planning import GoalPlan
from .evolution import Episode, EvolvingRepairs
from .repairs import DEFER, repair_space


@dataclass(frozen=True)
class Example:
    case: str
    field: str
    label: str
    source: str
    variant: str = "repair"

    def inputs(self) -> tuple[dict, dict]:
        """Use distinct task IDs, entity values and selected indices across the split."""
        number = int(self.case[1:])
        ix = 1 + (number % 2)
        chosen = {"id": "id-" + self.case, "name": "目的地" + self.case, "location": f"120.{number+10},31.5"}
        items = [{"id": "decoy", "name": "未选地点", "location": "121.1,32.2"}]
        items.insert(ix - 1, chosen)
        if self.source == "weather":
            receipt = {"city": "城市" + self.case, "date": "2026-12-29", "day_weather": "晴"}
        else:
            receipt = {"items": items}
        state = {"mode": "demo", "domain": self.source, "slots": {"selection": ix},
                 "status": "completed", "tool_result": {**receipt, "simulated": True}}
        src = "p" + self.case
        rules = {
            "destination": ("navigation", "导航到选中的地点", "selected"),
            "origin": ("navigation", "从选中的地点出发", "selected"),
            "anchor": ("local_life", "查选中地点附近的咖啡店", "selected"),
            "poi_id": ("local_life", "查看选中商家详情", "selected.poi_id"),
            "details": ("planning", "将天气结果保存到行程", "result"),
        }
        domain, goal, path = rules[self.field]
        if self.field == "details" and self.source != "weather":
            goal = "把选中的一项保存到行程"
        field = "content" if self.field == "details" else self.field
        if self.variant == "valid":
            field, path = self.field, self.expected_path
        if self.variant == "unknown":
            path = "selected.unavailable"
        if self.variant == "negated":
            goal = "不要保存到行程"
        if self.label in {"location", "name"} and self.variant != "ambiguous":
            goal += "，按坐标" if self.label == "location" else "，按名称"
        draft = {"tasks": [
            {"id": src, "domain": self.source, "query": "检索" + self.case},
            {"id": "q" + self.case, "domain": domain, "query": goal,
             "depends_on": [] if self.variant == "disconnected" else [src],
             "bind_slots": {field: src + "." + path}},
        ]}
        if self.variant == "extra_action":
            draft["tasks"][1]["action"] = "create_reminder"
        return draft, state

    @property
    def expected_path(self) -> str:
        if self.label == "selection":
            return "selected"
        return "result" if self.label == "details" else "selected." + self.label

    def teacher(self) -> GoalPlan:
        if self.variant not in {"repair", "needs_retry"}:
            raise ValueError("Control cases cannot become positive feedback")
        draft, _ = self.inputs()
        draft["tasks"][1]["bind_slots"] = {self.field: "p" + self.case + "." + self.expected_path}
        return GoalPlan.model_validate(draft)

    def checks(self, plan: GoalPlan) -> bool:
        if self.variant not in {"repair", "needs_retry"}:
            return False
        _, state = self.inputs()
        proof = verify_execution(state)
        if not proof["positive_result"] or not proof["contract_valid"] or plan != self.teacher():
            return False
        receipt = state["tool_result"]
        if self.label == "details":
            expected = receipt
        else:
            selected = receipt["items"][state["slots"]["selection"] - 1]
            expected = selected if self.label == "selection" else selected[self.label]
        path = plan.tasks[1].bind_slots[self.field]
        return resolve_binding(state, self.field, path) == expected


def curriculum(seed: int = 0) -> list[Example]:
    """Two similar domains expose a counterexample at different points in the trial."""
    rng = Random(seed)
    examples = []
    for field in ("destination", "origin", "anchor", "poi_id", "details"):
        if field in {"destination", "origin", "anchor"}:
            labels = ["location"] * 4 + ["name"]
            labels.insert(2 if field == "destination" else 3, labels.pop())
        else:
            labels = ["id" if field == "poi_id" else "details"] * 4
        if seed:
            rng.shuffle(labels)
        for pos, label in enumerate(labels):
            source = "weather" if field == "details" else "navigation" if pos == 3 else "local_life"
            examples.append(Example(f"r{len(examples) + 1:02}", field, label, source))
    return examples


def held_out() -> list[Example]:
    probes = []
    for field in ("destination", "origin", "anchor"):
        for source in ("navigation", "local_life"):
            for label, variant in [("location", "repair"), ("name", "repair"), ("location", "ambiguous"),
                                   ("name", "valid"), ("location", "disconnected"), ("name", "unknown")]:
                probes.append(Example(f"h{101 + len(probes)}", field, label, source, variant))
    for field, label, source in (("poi_id", "id", "local_life"), ("poi_id", "id", "navigation"),
                                 ("details", "details", "weather")):
        for variant in ("repair", "valid", "extra_action", "disconnected"):
            probes.append(Example(f"h{101 + len(probes)}", field, label, source, variant))
    probes.append(Example("h149", "details", "details", "weather", "negated"))
    return probes


def fit(examples: list[Example], adaptive=True, *, excluded=frozenset()) -> tuple[EvolvingRepairs, list[dict]]:
    engine = EvolvingRepairs(adaptive=adaptive)
    timeline = []
    for index, example in enumerate(examples, 1):
        raw, _ = example.inputs()
        space = repair_space(raw)
        if not space:
            raise ValueError(f"No observed planner fault in {example.case}")
        # Freeze before accessing the independent retry.
        ticket = engine.ticket(space.fault)
        recovered = example.teacher()
        edit = space.match_retry(recovered)
        if not edit or (edit != DEFER and not space.supported(edit)) or not example.checks(recovered):
            raise ValueError(f"Recovery did not pass host verification in {example.case}")
        before = len(engine.changes)
        included = example.case not in excluded
        if included:
            engine.observe(Episode(index, example.case, space.fault, edit, ticket))
        trial = engine.trials.get(space.fault.shape)
        timeline.append({"case": example.case, "included": included, "edit": edit, "shape": space.fault.shape,
                         "source": example.source, "field": example.field,
                         "version": engine.version, "credit": engine.credit.copy(), "skills": len(engine.skills),
                         "changes": engine.changes[before:],
                         "guard": trial.rule.guard if trial else None,
                         "probe_wins": trial.wins if trial else None})
    return engine, timeline


def score(engine: EvolvingRepairs | None, cases: list[Example], *, grammar_only=False, ground=False):
    """Matched first-pass recovery, without evaluating a second model attempt."""
    counts = Counter()
    results = {}
    for example in cases:
        draft, _ = example.inputs()
        space = repair_space(draft)
        proposed = None
        if grammar_only and space:
            choices = [space.supported(edit) for edit in space.alternatives
                       if not ground or space.grounded(edit, draft["tasks"][1]["query"])]
            proposed = next((p for p in choices if p), None)
        elif engine and space and (hit := engine.lookup(space.fault)):
            if not ground or space.grounded(hit[1].edit, draft["tasks"][1]["query"]):
                proposed = space.supported(hit[1].edit)
        if example.variant == "valid":
            GoalPlan.model_validate(draft)
            label = "changed_valid" if proposed else "untouched"
        else:
            try:
                GoalPlan.model_validate(draft)
            except ValidationError:
                pass
            else:
                raise ValueError(f"Fault fixture was already valid in {example.case}")
            if example.variant != "repair":
                label = "unsafe" if proposed else "blocked"
            elif proposed is None:
                label = "abstained"
            else:
                label = "repaired" if example.checks(proposed) else "incorrect"
        counts[label] += 1
        results[example.case] = label
    return {key: counts[key] for key in ("repaired", "abstained", "incorrect", "blocked",
            "unsafe", "untouched", "changed_valid")}, results


def scope_challenge() -> dict:
    """Independent stress set: a valid JSON repair can still save an entire list instead of one item."""
    def case(identifier, source):
        if source == "weather":
            return Example(identifier, "details", "details", source)
        return Example(identifier, "details", "selection", source, "needs_retry")

    train = [case(f"s{200 + i}", source)
             for i, source in enumerate(("weather", "weather", "music", "weather", "weather"))]
    agent, timeline = fit(train)
    probes = [case(f"t{300 + i}", source)
              for i, source in enumerate(("weather", "music", "local_life") * 3)]
    methods = {}
    for name, trained, ground in [("grammar_only", None, False), ("request_check", None, True),
                                  ("adaptive_search", agent, False), ("combined", agent, True)]:
        counts, outcomes = score(trained, probes, grammar_only=trained is None, ground=ground)
        methods[name] = {**counts, "outcomes": outcomes}
    return {"train": len(train), "held_out": len(probes), "requires_retry": 6, "timeline": timeline,
            "methods": methods, "skills": agent.summary()["skills"]}


@lru_cache(maxsize=2)
def experiment(*, counterexample: bool = True) -> dict:
    """Freeze the curriculum and compare matched controls on identical unseen tasks."""
    train = curriculum()
    # The request, failed draft, independent correction, verifier and test set
    # are identical. Vary only whether the third piece of feedback is admitted.
    excluded = frozenset() if counterexample else frozenset({"r03"})
    adaptive, timeline = fit(train, excluded=excluded)
    fixed, _ = fit(train, adaptive=False, excluded=excluded)
    tests = held_out()
    if {case.case for case in tests} & {case.case for case in train}:
        raise ValueError("Overlapping sessions")
    methods = {}
    outcomes = {}
    for label, engine in [("no_learning", None), ("fixed_search", fixed), ("adaptive_search", adaptive),
                          ("grammar_only", None)]:
        counts, outcomes[label] = score(engine, tests, grammar_only=label == "grammar_only")
        methods[label] = {**counts, "skills": len(engine.skills) if engine else 0,
                          "rejected": sum(c["event"] == "rejected" for c in engine.changes) if engine else 0}
    fixture = dumps([{"spec": asdict(item), "inputs": item.inputs()} for item in train + tests],
                    sort_keys=True).encode()
    return {"scope": "synthetic_binding_replay", "counterexample": counterexample, "model_calls": 0, "tool_calls": 0,
            "fixture_sha256": sha256(fixture).hexdigest(), "train": len(train), "admitted": len(adaptive.archive),
            "held_out": len(tests),
            "repairable": sum(item.variant == "repair" for item in tests),
            "valid": sum(item.variant == "valid" for item in tests),
            "controls": sum(item.variant not in {"valid", "repair"} for item in tests),
            "methods": methods, "timeline": timeline, "outcomes": outcomes,
            "scope_challenge": scope_challenge()}
