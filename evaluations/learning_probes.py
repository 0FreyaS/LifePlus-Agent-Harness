"""Provider-independent, generated two-goal tasks for optional live evaluations.

A clean first attempt and a deliberately damaged binding measure different
things. The learner can only see eligible model corrections in the fit split.
The scorer, gold and held-out examples are never part of a model prompt.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json

from pydantic import ValidationError

from car_agent.bindings import resolve_binding
from car_agent.execution_verification import verify_execution
from car_agent.learning.evolution import Episode, EvolvingRepairs
from car_agent.learning.repairs import DEFER, parse_draft, repair_space
from car_agent.task_planning import GoalPlan, planning_prompt
from .learning_transfer import forecast
from .planner_cases import case, grade_goals, task

ANCHOR = datetime.fromisoformat("2026-12-29T09:00:00+08:00")
CITIES = "南京 广州 厦门 西安 青岛 昆明 深圳 沈阳 宁波 苏州 大连 济南 成都 武汉 洛阳 西宁 杭州 合肥".split()
LINKS = ["，然后", "。完成后", "，等结果返回后", "，接下来请", "，再帮我", "，之后"]
WEATHER = ["查询{}的天气", "看看{}今天的天气", "帮我查明天{}的天气预报", "麻烦查一下{}的天气"]
ROUTES = ["规划从{}站到{}公园的步行路线", "查从{}广场到{}中心的驾车路线", "查一下从{}桥到{}站的骑行路线"]
PLACES = ["书店", "咖啡馆", "花店", "茶馆", "商场", "便利店"]


@dataclass(frozen=True)
class Probe:
    key: str
    family: str
    request: str
    draft: dict
    expected: GoalPlan
    evidence: dict
    terms: tuple[str, ...]
    field: str
    selected_attribute: str

    def messages(self, clean=False):
        user = self.request
        if not clean:
            user += ("\n下面是含一处绑定错误的 JSON 草稿。保留每个任务的 id、query、domain、依赖与任务顺序，"
                     "只修正这一处绑定以满足原始请求，返回完整计划 JSON。\n" +
                     json.dumps(self.draft, ensure_ascii=False, separators=(",", ":")))
        return [{"role": "system", "content": planning_prompt(now=ANCHOR)}, {"role": "user", "content": user}]

    def grade(self, plan, clean=False) -> bool:
        if plan is None:
            return False
        if not clean:
            return plan == self.expected
        # New plans can use their own IDs and wording. Grade only the stated
        # structural contract, binding and source terms, never full semantics.
        source, target = self.expected.tasks
        suffix = target.bind_slots[self.field].split(".", 1)[1]
        spec = case(self.key, self.family, self.request, [
            task("before", source.domain, "", query_terms=self.terms),
            task("after", target.domain, "", binds={self.field: ["before", suffix]})])
        return grade_goals(spec, plan)["passed"]

    def verified(self, plan) -> bool:
        if not self.grade(plan):
            return False
        proof = verify_execution(self.evidence)
        if not (proof["contract_valid"] and proof["positive_result"]):
            return False
        receipt = self.evidence["tool_result"]
        value = resolve_binding(self.evidence, self.field, plan.tasks[1].bind_slots[self.field])
        if self.family == "weather":
            return value == receipt
        if self.family == "route":
            return value == receipt["route_result"]
        selected = receipt["items"][self.evidence["slots"]["selection"] - 1]
        if self.family == "subset":
            return value == selected
        return value == selected[self.selected_attribute]


def make(number: int, family: str, error: str) -> Probe:
    """The expected field and path are authored independently of the repair grammar."""
    label = f"景点{number}"
    city = CITIES[number % len(CITIES)]
    source_id = f"lookup{number}"
    target_id = f"next{number}"
    state = {"mode": "demo", "status": "completed", "slots": {}, "action": ""}
    receipt = {"simulated": True}
    field, target, path = "details", "planning", "result"
    incoming, bad_path = error, path
    if family == "weather":
        source = "weather"
        start = WEATHER[number // 3 % len(WEATHER)].format(city)
        end = ["保存完整天气结果到行程", "把天气回执存入行程", "将本次天气结果保存到行程"][number % 3]
        end += f"《出行备忘{number}》"
        receipt.update(city=city, date="2026-12-30" if "明天" in start else "2026-12-29", day_weather="晴")
        terms = (city,)
    elif family == "route":
        source, path, bad_path = "navigation", "route", "route"
        start = ROUTES[number // 2 % len(ROUTES)].format(city, label)
        end = ["保存完整路线到行程", "把这份路线结果存入行程"][number % 2]
        receipt.update(items=[{"name": label, "id": source_id}],
                       route_result={"distance_m": number + 100, "duration_s": number + 20, "simulated": True})
        state["slots"] = {"selection": 1, "route_requested": True}
        terms = (city, label)
    else:
        source = "navigation" if number % 3 == 1 else "local_life"
        if family == "subset":
            source = "music" if number % 2 else "local_life"
        landmark = "晨光" + str(number)
        start = {"navigation": f"检索{city}的{landmark}公园", "music": f"搜索歌曲《{landmark}》",
                 "local_life": f"在{city}找{landmark}{PLACES[number % len(PLACES)]}"}[source]
        terms = (landmark,)
        selected = {"id": source_id, "name": landmark, "location": f"120.{number},31.8"}
        items = [{"id": "other", "name": "另一项", "location": "121.0,31.0"}]
        items.insert(number % 2, selected)
        receipt["items"] = items
        state["slots"] = {"selection": number % 2 + 1}
        if family == "subset":
            end, path, incoming = "把我选中的一项保存到行程", "selected", "content"
        elif family == "poi_id":
            end, target = "查看选中商家的详情", "local_life"
            incoming = field = "poi_id"
            bad_path, path = "selected.poi_id", "selected.id"
        else:
            target = "local_life" if family == "anchor" else "navigation"
            incoming = field = family
            bad_path, path = "selected", "selected." + error
            cue = "按名称" if error == "name" else "按坐标"
            end = cue + {"origin": "从选中的地点去火车站", "destination": "导航到我选中的地点",
                         "anchor": "查选中地点附近的餐厅"}[family]
    state.update(domain=source, tool_result=receipt)
    gold = {"tasks": [
        {"id": source_id, "domain": source, "query": start},
        {"id": target_id, "domain": target, "query": end, "depends_on": [source_id],
         "bind_slots": {field: f"{source_id}.{path}"}}]}
    draft = deepcopy(gold)
    draft["tasks"][1]["bind_slots"] = {incoming: f"{source_id}.{bad_path}"}
    request = start + LINKS[number % len(LINKS)] + end
    attribute = error if family in {"destination", "origin", "anchor", "poi_id"} else ""
    return Probe(str(number), family, request, draft, GoalPlan.model_validate(gold), state, terms, field, attribute)


def probes(round_index: int):
    """Each round starts with a fresh policy. Fit and held-out keys never overlap."""
    fit = []
    for field, aliases in [("weather", ("content", "weather_result", "result")),
                           ("route", ("content", "result", "route"))]:
        fit.extend((field, key) for key in [aliases[0]] * 4 + [aliases[1]] * 4 + [aliases[2]] * 2)
    bindings = []
    for field in ("destination", "origin", "anchor"):
        labels = ["location"] * 4
        labels.insert(2 if field == "destination" else 3, "name")
        bindings.extend((field, key) for key in labels)
    bindings += [("poi_id", "id")] * 4
    # Rotate which family faces pressure from the eight-condition capacity.
    fit = bindings + fit if round_index % 2 else fit + bindings
    held_out = [("weather", a) for a in ("result", "content", "weather_result")]
    held_out += [("route", a) for a in ("route", "result", "content")]
    held_out += [(field, cue) for field in ("origin", "destination", "anchor") for cue in ("name", "location")]
    held_out += [("poi_id", "id"), ("subset", "selection"), ("subset", "selection")]
    start = 1000 + round_index * 101
    for i, (family, key) in enumerate(fit + held_out):
        yield "fit" if i < len(fit) else "test", make(start + i, family, key)


class TrialGroup:
    """Same teacher stream for all treatments. Held-out outputs can never update any policy."""
    def __init__(self):
        self.policies = {"fixed": EvolvingRepairs(adaptive=False, transfer=False, pack=False),
                         "adaptive": EvolvingRepairs(transfer=False, pack=False),
                         "transfer": EvolvingRepairs(pack=False),
                         "expanded": EvolvingRepairs(pack=False, program_limit=10),
                         "packed_direct": EvolvingRepairs(transfer=False), "packed": EvolvingRepairs()}

    def predict(self, probe):
        return {name: forecast(probe.draft, probe.request, policy)
                for name, policy in {**self.policies, "static": None}.items()}

    def observe(self, probe, accepted: bool):
        if not accepted:
            return
        space = repair_space(probe.draft)
        edit = space.match_retry(probe.expected)
        if not probe.verified(probe.expected) or not edit or (
                edit != DEFER and (not space.supported(edit) or not space.grounded(edit, probe.request))):
            raise ValueError("Invalid teaching example")
        for policy in self.policies.values():
            policy.observe(Episode(len(policy.archive) + 1, probe.key, space.fault, edit, policy.ticket(space.fault)))


def score(probe, response: str, phase: str, policies: TrialGroup, predictions: dict) -> dict:
    draft = parse_draft(response)
    try:
        plan = GoalPlan.model_validate(draft)
    except ValidationError:
        plan = None
    clean = phase == "clean"
    passed = probe.grade(plan, clean=True) if clean else probe.verified(plan)
    if clean:
        # Estimate opportunities on naturally invalid drafts separately from
        # injected faults. Valid-but-wrong plans remain untouched.
        predictions = {} if plan else {k: forecast(draft, probe.request, p)
                                        for k, p in {**policies.policies, "static": None}.items()}
    methods = {k: "abstained" if p is None else "correct" if probe.grade(p, clean) else "incorrect"
               for k, p in predictions.items()}
    return {"phase": phase, "family": probe.family, "valid": plan is not None, "passed": passed, "methods": methods}
