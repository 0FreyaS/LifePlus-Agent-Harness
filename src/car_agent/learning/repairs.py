"""Closed grammar for learning how to repair invalid GoalPlan bindings.

A draft never leaves this call. A learned edit can change one binding on an
existing edge, never a goal, action, dependency, source task or user query.
"""
from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass

from pydantic import ValidationError

from ..task_planning import GoalPlan

EDITS = {
    "details": "保留原始证据，接收字段改为 details",
    "id": "读取选中地点的 id",
    "name": "读取选中项的名称",
    "location": "读取选中地点的坐标",
}
PLACES = {"local_life", "navigation"}
DEFER = "defer"


def receipt_fields(source: str, path: str) -> tuple[str, ...]:
    """Only these misspelled receivers can take the same complete receipt."""
    if path == "route" and source in PLACES:
        return "content", "result", "route"
    if path == "result" and source in {"weather", "local_life", "music"}:
        return ("content", "result", "weather_result") if source == "weather" else ("content", "result")
    return ()


_SAVE = re.compile("保存|存入|存到|存进|加入行程")
_SUBSET = re.compile(
    "选中|选的|挑的|点的|这[一首家条项]|那[一首家条项]|单个|单项|某一|其中|只|仅|摘要|简写|部分|第[一二三四五六七八九十0-9]"
)
_RECEIPTS = {
    "weather": re.compile("天气|气象|预报"),
    "route": re.compile("路线|路径|路书"),
    "music": re.compile("歌曲|音乐|搜歌|首歌|歌单"),
    "local_life": re.compile("商家|附近|餐厅|咖啡|影院|饭店|KTV", re.I),
}
_FULL_LIST = re.compile("(?:全部|所有|完整|整份)的?(?:搜索|查询|检索)?(?:结果|回执|列表|候选|商家|歌曲)")
_RECEIPT_PREFIX = re.compile(r"^(?:这次|这份|本次|本轮|刚才|上述)?(?:查到的|返回的|查询到的)?")
_ITINERARY = re.compile(r"(?:到|为|进|入)?行程(?:《[^《》\n]{1,80}》)?$")
_WRITE_OBJECT = {
    "weather": re.compile(r"(?:完整的?)?(?:天气|天气预报)?(?:查询|预报)?(?:完整的?)?(?:结果|回执|报告)|天气预报"),
    "route": re.compile(r"(?:完整的?)?(?:路线|路径)?(?:结果|回执|方案|报告)|完整路线"),
    "music": _FULL_LIST,
    "local_life": _FULL_LIST,
}
_PLACE_FIELD = re.compile(r"(?:按(?:照)?|依照|用|使用)(?:所选地点的?)?(?:名称|店名|地名|坐标|经纬度)")
_FIELD_ACTION = {
    "destination": re.compile("导航|前往|去往|设为终点"),
    "origin": re.compile("从|出发|设为起点"),
    "anchor": re.compile(r"(?:查|找|搜|检索|在).{0,16}(?:附近|周边)"),
}


def _save_matches(kind: str, request: str) -> bool:
    """Accept a named receipt as the save object, not a mention in the lookup."""
    text = re.sub(r"\s+", "", request).rstrip("。.!！")
    writes = list(_SAVE.finditer(text))
    if len(writes) != 1 or re.search("如果|假如|才保存|是否|能否|解释|示例|[“”「」]", text):
        return False
    write = writes[0]
    before, after = text[:write.start()], _ITINERARY.sub("", text[write.end():])
    # Both 保存…到行程 and 把…保存到行程 occur in the supported requests.
    # A missing or modified object always falls back to the model.
    if not after:
        moved = re.search(r"[把将]([^，,。；;把将]{1,40})$", before)
        if not moved:
            return False
        after = moved.group(1)
    return bool(_WRITE_OBJECT[kind].fullmatch(_RECEIPT_PREFIX.sub("", after)))


def _directed_at(field: str, request: str) -> bool:
    """A coordinate in a lookup clause cannot select a downstream field."""
    action = _FIELD_ACTION.get(field)
    if not action:
        return False
    for mention in _PLACE_FIELD.finditer(request):
        clause = re.split(r"[，,。；;！!]|然后|接着|之后|再", request[mention.end():], maxsplit=1)[0]
        if action.match(clause.lstrip()):
            return True
    return False


@dataclass(frozen=True)
class Fault:
    consumer: str
    field: str
    path: str
    source: str
    cue: str

    @property
    def shape(self) -> str:
        return f"{self.consumer}.{self.field} ← {self.path}"


@dataclass
class RepairSpace:
    fault: Fault
    alternatives: dict[str, GoalPlan]

    def match_retry(self, recovered: GoalPlan) -> str | None:
        """A retry that also changed the decomposition or constraints cannot teach this edit."""
        for edit, plan in self.alternatives.items():
            if recovered == plan:
                return edit
        # A *different* binding on the same goals/edges is evidence against
        # automatic repair. It can veto an edit but never teach a new action.
        exclude = {"tasks": {"__all__": {"bind_slots"}}}
        reference = next(iter(self.alternatives.values()))
        if recovered.model_dump(exclude=exclude) == reference.model_dump(exclude=exclude):
            return DEFER
        return None

    def supported(self, edit: str) -> GoalPlan | None:
        # Both names and coordinates can be valid strings. Never resolve ambiguous
        # meanings solely from a learned prior, even if the verifier accepts both.
        if len(self.alternatives) > 1 and edit != self.fault.cue:
            return None
        plan = self.alternatives.get(edit)
        return plan.model_copy(deep=True) if plan else None

    def grounded(self, edit: str, request: str) -> bool:
        """The model's paraphrase alone cannot authorize a broader interpretation."""
        if (edit not in self.alternatives or not isinstance(request, str) or not request or
                re.search("不要|不按|不用|别|忽略|禁止|无需|取消|拒绝|排除|并非|不是|不使用", request)):
            return False
        if edit == "details":
            plan = self.alternatives[edit]
            # A full-receipt write needs positive evidence for one source.
            # Multi-source saves, selected subsets and uncertain requests use
            # the ordinary planner retry and still require approval.
            if (len(plan.tasks) != 2 or not _SAVE.search(request) or re.search("别|不|删除", request)
                    or _SUBSET.search(request) or any(_SUBSET.search(t.query) for t in plan.tasks)):
                return False
            kind = "route" if self.fault.path == "route" else self.fault.source
            mentions = {key for key, pattern in _RECEIPTS.items() if pattern.search(request)}
            if mentions != {kind}:
                return False
            return _save_matches(kind, request)
        if edit == "id":
            return bool(re.search("详情|详细信息|详细资料", request))
        return _cue(request) == edit and _directed_at(self.fault.field, request)


def _choices(fault: Fault, query: str) -> tuple[str, ...]:
    source, target, field, path = fault.source, fault.consumer, fault.field, fault.path
    if target == "planning":
        if (field not in receipt_fields(source, path) or
                not _SAVE.search(query) or
                re.search(r"别|不|无需|不要|取消|提醒|删除|拒绝", query)):
            return ()
        return ("details",)
    if source in PLACES and target == "local_life" and field == "poi_id" and path in (
            "selected.poi_id", "selected", "selected.poiId"):
        return ("id",)
    if source in PLACES and ((target == "navigation" and field in {"origin", "destination"})
                             or (target == "local_life" and field == "anchor")):
        if path in {"selected.lnglat", "selected.coordinates", "selected.coordinate"}:
            return ("location",) if fault.cue != "name" else ()
        if path == "selected":
            return ("name", "location")
    return ()


def _cue(query: str) -> str:
    names, coords = bool(re.search("名称|店名|地名", query)), bool(re.search("坐标|经纬度", query))
    if names == coords or re.search("不要|不按|不用|别用|排除|忽略|禁止|无需", query):
        return "unspecified"
    return "name" if names else "location"


def parse_draft(value) -> dict | None:
    """Support raw LangChain wrappers and plain test doubles. Reject duplicate JSON keys."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate key")
        return result

    if isinstance(value, dict) and {"raw", "parsed", "parsing_error"} <= value.keys():
        value = getattr(value["raw"], "content", None)
    if isinstance(value, str):
        if len(value) > 48000:
            return None
        try:
            value = json.loads(value, object_pairs_hook=unique)
        except (ValueError, RecursionError):
            return None
    if isinstance(value, dict) and set(value) == {"tasks"}:
        return value
    return None


def repair_space(value) -> RepairSpace | None:
    draft = parse_draft(value)
    if not draft:
        return None
    tasks = draft["tasks"]
    if (not isinstance(tasks, list) or not 2 <= len(tasks) <= 6 or
            not all(isinstance(t, dict) and isinstance(t.get("id"), str)
                    and isinstance(t.get("domain"), str) and isinstance(t.get("query"), str)
                    and isinstance(t.get("depends_on", []), list)
                    and isinstance(t.get("bind_slots", {}), dict) and len(t.get("bind_slots", {})) <= 9
                    for t in tasks)):
        return None
    try:
        GoalPlan.model_validate(draft)
    except ValidationError:
        pass
    else:
        return None  # Valid plans are outside this optimizer's authority.
    domains = {t["id"]: t["domain"] for t in tasks}
    for index, target in enumerate(tasks):
        for field, path in target.get("bind_slots", {}).items():
            if not isinstance(path, str) or not isinstance(field, str):
                return None
            identifier, _, suffix = path.partition(".")
            if identifier not in domains or identifier not in target.get("depends_on", []):
                continue
            fault = Fault(target["domain"], field, suffix, domains[identifier], _cue(target["query"]))
            plans = {}
            for edit in _choices(fault, target["query"]):
                attempt = deepcopy(draft)
                bindings = attempt["tasks"][index]["bind_slots"]
                if edit == "details":
                    if "details" in bindings:
                        continue
                    bindings["details"] = bindings.pop(field)
                else:
                    bindings[field] = f"{identifier}.selected.{edit}"
                try:
                    plans[edit] = GoalPlan.model_validate(attempt)
                except ValidationError:
                    continue
            if plans:
                return RepairSpace(fault, plans)
    return None
