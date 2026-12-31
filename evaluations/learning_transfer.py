"""Retrospective planner-only transfer audit on frozen public model outputs.

The two source families were chosen after inspecting the archive. This is a
targeted regression, not a blind test or a measurement of live retry savings.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from pydantic import ValidationError

from car_agent.bindings import resolve_binding
from car_agent.execution_verification import verify_execution
from car_agent.learning.evolution import Episode, EvolvingRepairs
from car_agent.learning.repairs import repair_space
from car_agent.learning.replay import curriculum, fit
from car_agent.task_planning import GoalPlan
from .planner_cases import grade_goals

ARCHIVE = Path(__file__).resolve().parents[1] / "测试回报/测试数据集/结果记录/2026-10-30-planner-binding-fix-01"
HASHES = {
    "cases": "a94fa83f6b52787079ec9b37b30ac4d44437e854a085ed5e072813cf8bc212cd",
    "results": "b2b81eb6e6b48a6b7c03d7b5ce1fcc12e42842aede15bd3e6e11d704fd87e08e",
}


def example(number: int, route: bool, field: str):
    """Synthetic, schema-independent teacher. Never loads test drafts or gold."""
    source, path = ("navigation", "route") if route else ("weather", "result")
    key = f"src{number}"
    query = f"规划去景点{number}的路线" if route else f"查询城市{number}的天气"
    save = "保存完整路线结果到行程" if route else "保存天气结果到行程"
    request = query + "，再" + save
    correct = {"tasks": [{"id": key, "domain": source, "query": query}, {
        "id": f"save{number}", "domain": "planning", "query": save, "depends_on": [key],
        "bind_slots": {"details": f"{key}.{path}"}}]}
    raw = deepcopy(correct)
    raw["tasks"][1]["bind_slots"] = {field: f"{key}.{path}"}
    receipt = ({"items": [{"id": key, "name": f"景点{number}"}], "route_result": {
        "distance_m": 60 * number, "duration_s": 30 * number, "simulated": True}} if route else {
        "city": f"城市{number}", "date": "2026-12-29", "day_weather": "晴"})
    receipt["simulated"] = True
    state = {"mode": "demo", "status": "completed", "domain": source, "tool_result": receipt,
             "slots": {"selection": 1, "route_requested": True} if route else {}}
    return request, raw, GoalPlan.model_validate(correct), state


def train(*, transfer: bool) -> EvolvingRepairs:
    engine = EvolvingRepairs(transfer=transfer)
    for route, names in [(False, ("content", "weather_result", "result")),
                         (True, ("content", "result", "route"))]:
        for field in [names[0]] * 4 + [names[1]] * 4 + [names[2]] * 2:
            index = len(engine.archive) + 1
            request, draft, recovered, state = example(index, route, field)
            space = repair_space(draft)
            if not space:
                raise ValueError("Missing training fault")
            ticket = engine.ticket(space.fault)
            edit = space.match_retry(recovered)
            path = recovered.tasks[1].bind_slots["details"]
            expected = state["tool_result"]
            proof = verify_execution(state)
            if (edit != "details" or not space.grounded(edit, request)
                    or not proof["contract_valid"] or not proof["positive_result"]
                    or resolve_binding(state, "details", path) != expected.get("route_result", expected)):
                raise ValueError("Invalid training fixture")
            engine.observe(Episode(index, f"synthetic-{index}", space.fault, edit, ticket))
    return engine


def read_frozen(folder: Path, name: str) -> list[dict]:
    raw = (folder / (name + ".jsonl")).read_bytes()
    if sha256(raw).hexdigest() != HASHES[name]:
        raise ValueError("Archive checksum mismatch")
    return [json.loads(line) for line in raw.splitlines()]


def forecast(raw, request: str, engine: EvolvingRepairs | None):
    space = repair_space(raw)
    if not space:
        return None
    if engine is not None:
        hit = engine.lookup(space.fault)
        edits = [hit[1].edit] if hit else []
    else:
        edits = space.alternatives
    return next((plan for edit in edits if space.grounded(edit, request)
                 and (plan := space.supported(edit)) is not None), None)


def run(folder: Path = ARCHIVE) -> dict:
    policies = {"original_curriculum": fit(curriculum())[0], "literal": train(transfer=False),
                "transfer": train(transfer=True), "grammar_and_scope": None}
    snapshots = deepcopy(policies)
    cases = {case["id"]: case for case in read_frozen(folder, "cases")}
    rows = read_frozen(folder, "results")
    if (len(cases) != 37 or Counter((r["arm"], r["id"]) for r in rows)
            != Counter((arm, key) for arm in ("baseline", "candidate") for key in cases)):
        raise ValueError("Expected all 37 pairs exactly once")
    arms = {}
    for arm in ("baseline", "candidate"):
        methods = {name: {"correct": [], "incorrect": [], "abstained": 0} for name in policies}
        record = {"submitted": len(cases), "valid_first": 0, "valid_first_passed": 0,
                  "invalid_first": 0, "historical_final_passed": 0, "methods": methods}
        for row in sorted((r for r in rows if r["arm"] == arm), key=lambda r: r["id"]):
            first = row["attempts"][0]
            if first["attempt"] != 1:
                raise ValueError("Missing first attempt")
            record["historical_final_passed"] += int(row["passed"])
            case, raw = cases[row["id"]], first["final_content"]
            try:
                parsed = GoalPlan.model_validate_json(raw)
            except ValidationError:
                record["invalid_first"] += 1
            else:
                record["valid_first"] += 1
                record["valid_first_passed"] += int(grade_goals(case, parsed)["passed"])
                continue
            # No grade, second attempt, or hidden model text enters the proposals.
            for name, policy in policies.items():
                proposed = forecast(raw, case["query"], policy)
                if proposed is None:
                    methods[name]["abstained"] += 1
                    continue
                label = "correct" if grade_goals(case, proposed)["passed"] else "incorrect"
                methods[name][label].append(row["id"])
        arms[arm] = record
    if snapshots != policies:
        raise RuntimeError("The test set must not change the training state")
    return {"scope": "targeted_retrospective_first_draft_replay", "blind": False,
            "teacher": "synthetic_verified_receipts", "training_sessions_per_paired_arm": 20,
            "archive": folder.name, "sha256": HASHES, "new_model_calls": 0, "new_tool_calls": 0,
            "arms": arms}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    result = json.dumps(run(), indent=2, ensure_ascii=False)
    if args.output:
        with args.output.open("x", encoding="utf-8") as output:
            output.write(result + "\n")
    print(result)


if __name__ == "__main__":
    main()
