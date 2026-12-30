"""Version 2 of the synthetic planning grader.

This is a conservative recognizer for the benchmark's Chinese instructions.
A recognized contradiction fails. Unrecognized language is not positive
feedback. Resolving fixture bindings never proves a write took place.
"""
from dataclasses import dataclass
from itertools import permutations
import re
import unicodedata

from car_agent.bindings import resolve_binding
from car_agent.task_planning import GoalPlan

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"


@dataclass(frozen=True)
class Assessment:
    structure: str
    semantics: str
    binding_value: str
    reason: str
    execution: str = "unobserved"

    @property
    def end_to_end(self):
        if self.verdict not in (PASS, UNKNOWN) or self.execution == FAIL:
            return FAIL
        return PASS if self.verdict == PASS and self.execution == "verified" else UNKNOWN

    @property
    def verdict(self):
        if self.structure != PASS:
            return self.structure
        if self.semantics == FAIL:
            return "semantic"
        if self.binding_value == FAIL:
            return "value"
        if UNKNOWN in (self.semantics, self.binding_value):
            return UNKNOWN
        return PASS


def normalize(text):
    return re.sub(r"[\s《》「」“”]", "", unicodedata.normalize("NFKC", text)).lower()


def polarity(text, pattern):
    """Collect evidence locally; do not count a negated distractor as a target."""
    positive = negative = False
    for match in re.finditer(pattern, text):
        clause = re.split(r"[,;。!?]|而是|改为|改用|但要|只用|只把|只取|只保存|只存", text[:match.start()])[-1]
        if re.search(r"(?:不要|不必|不需要|无需|别|而非|不是|禁止|不用|不能|不含|不选|排除|不).{0,12}$", clause):
            negative = True
        else:
            positive = True
    return positive, negative


def choose(text, wanted, alternative=None):
    yes, negated = polarity(text, wanted)
    opposite = alternative and polarity(text, alternative)[0]
    if negated or opposite:
        return FAIL
    return PASS if yes else UNKNOWN


def ordinal(text, expected):
    labels = "一二三四五六七八九十"
    numbers = set()
    for match in re.finditer(r"(?:第|序号为?|排名?|编号)([0-9]+|[一二两三四五六七八九十]+)", text):
        token = match[1].replace("两", "二")
        if len(token) > 6 or not (token.isdecimal() or len(token) == 1):
            return UNKNOWN
        n = int(token) if token.isdecimal() else labels.index(token) + 1
        if polarity(text, re.escape(match[0]))[1]:
            if n == expected:
                return FAIL
        else:
            numbers.add(n)
    if re.search(r"首[个条项]", text):
        numbers.add(1)
    if not numbers:
        return UNKNOWN
    return PASS if numbers == {expected} else FAIL


ALL = r"全部|所有|整[份张个批条套]|全量|全文|完整|全都"
ONE = r"选[中定的好取]|挑[中的]|点[的中]|单[首曲项个]|[那这]一?首|[一1]项"
WEATHER = r"天气|气象|预报"
ROUTE = r"路线|路径|路书|线路|导航|路程"
SONG = r"歌曲|音乐|歌单|单曲|首歌|搜歌|找歌"
SHOP = r"商家|店铺|商户|店家|门店|店名"
NAME = r"名称|店名|地名|名字|全名|名号"
POINT = r"坐标|经纬度|经度和纬度"
SAVE = r"只存|仅存|保存|存[到入进下档]|记[下入到录]|写[入到进]|收录|加[到入进]|放[入进到]|留存|归档|备份|收进|存$"
SEARCH = r"搜索|检索|查找|搜|查|找|检阅|看看|查询"
MODES = {"步行": "步行|走路|徒步", "骑行": "骑行|骑车|自行车", "驾车": "驾车|开车|自驾|驾车出行"}


def control(text, waiting):
    independent = re.search(r"不必等|不用等|无需等|不需要等|无须等|不依赖|独立|同时|并行|同步|不等|无论|不管", text)
    remainder = re.sub(r"(?:不必|不用|无需|不需要|无须|不)等", "", text)
    dependent = re.search(r"没查到就不要|未成功就不|成功.{0,5}(?:才|再|后)|查到了再|等.{0,8}(?:再|才)|"
                          r"(?:拿到|得到|收到).{0,8}(?:再|才)|(?:只有|必须).{0,8}成功", remainder)
    if (waiting and independent) or (not waiting and dependent):
        return FAIL
    return PASS if dependent or independent else UNKNOWN


def direction(text, station, from_station):
    place = re.escape(station)
    starts = rf"(?:从|由|起点是|起点为|自){place}|{place}(?:出发|为起点|作为起点)"
    ends = rf"(?:到|去|前往|至|终点是|终点为){place}|{place}(?:为终点|作为终点)"
    return choose(text, starts, ends) if from_station else choose(text, ends, starts)


def checks(case, expected, text):
    """Interpret the candidate's language against the independent reference graph."""
    ref = normalize(expected.query)
    paths = expected.bind_slots
    source = {t.id: t for t in case.gold.tasks}
    if "或" in text and re.search(r"还是|或者|或是|或用|或第", text):
        yield "ambiguous", UNKNOWN
    if re.search(r"不要执行|禁止执行|取消操作|仅作示例|只解释|举例说明|改成相反", text):
        yield "intent", FAIL
    conditional = expected.domain == "music" and "天气没查到就不要" in text
    action_text = text.replace("天气没查到就不要", "") if conditional else text
    if expected.domain == "music":
        if re.match(r"(?:请|麻烦)?(?:不要|别|禁止|不许)(?:同时|并行|独立|不|等|查|天气|只有|无须)", text):
            yield "negated_control", FAIL
        action_text = re.sub(r"(?:不必|不用|无需|无须|不需要|不)等(?:待)?(?:天气)?(?:结果)?", "", action_text)
    for term in case.terms[expected.id]:
        if term in ("取消", "详情", "提醒"):
            continue
        word = normalize(term)
        yield "entity", choose(action_text, re.escape(word) + (r"(?![0-9])" if word[-1].isdigit() else ""))
    if re.search(r"(?:不必|无需|不用|不要|别|禁止)(?:再|去)?(?:列出|查看|搜|查|存|保存|删|撤销|取消|规划|导航)", action_text):
        yield "negated_action", FAIL
    if expected.domain == "weather":
        from .memory_cases import CITIES
        if any(city not in ref and polarity(text, city)[0] for city in CITIES):
            yield "other_city", FAIL
    for mode, pattern in MODES.items():
        if mode in ref:
            yield "travel_mode", choose(text, pattern, "|".join(p for k, p in MODES.items() if k != mode))
    if "details" in paths:
        key, path = paths["details"].split(".", 1)
        domain = source[key].domain
        yield "save", choose(text, SAVE + r"|复制|另存|新建", r"删除|撤销|取消|仅查看|改为播放")
        yield "itinerary", choose(text, r"行程|行旅计划|出行计划|行程单")
        full = path in ("result", "route")
        if domain == "planning":
            # Distinguish the *source* list from the destination itinerary.
            reduced = re.sub(r"(?:作为|到|入|进|为|新建|另存)(?:一条|一个)?新?行程(?:中|里|的内容)?|新行程", "", text)
            order = [s for s in case.gold.tasks if not s.bind_slots]
            for i, form in enumerate((r"前者|前一份|第一份清单", r"后者|后一份|第二份清单")):
                reduced = re.sub(form, "提醒" if "提醒" in order[i].query else "行程", reduced)
            reminder = "提醒" in source[key].query
            yield "list_source", choose(reduced, "提醒", "行程") if reminder else choose(reduced, "行程", "提醒")
            if full:
                yield "list_scope", choose(reduced, ALL + r"|每一条", r"第[0-9一二三四五]|序号|选中")
            else:
                yield "list_index", ordinal(reduced, int(path.split(".")[-1]) + 1)
                if polarity(reduced, ALL)[0]:
                    yield "list_scope", FAIL
            return
        yield "scope", choose(text, ALL, ONE) if full else choose(text, ONE, ALL)
        if domain in ("navigation", "weather"):
            yield "receipt", choose(text, ROUTE, WEATHER) if domain == "navigation" else choose(text, WEATHER, ROUTE)
        elif len(source) > 2:
            yield "selection_source", choose(text, SONG, SHOP) if domain == "music" else choose(text, SHOP, SONG)
        elif polarity(text, SHOP + "|" + WEATHER + "|" + ROUTE)[0]:
            yield "selection_source", FAIL
    elif "reminder_id" in paths:
        yield "cancel", choose(text, r"取消|撤销|删除|删掉|移除|作废|撤掉", r"新增|新建|创建|保留全部|取消全部|全部取消")
        if polarity(text, "所有|每个|全体|全部")[0]:
            yield "scope", FAIL
        yield "ordinal", ordinal(text, int(paths["reminder_id"].split(".")[-2]) + 1)
    elif "poi_id" in paths:
        key = paths["poi_id"].split(".")[0]
        labels = {k: re.escape(normalize(v[0])) for k, v in case.terms.items() if source[k].domain == "local_life"
                  and not source[k].bind_slots}
        yield "detail", choose(text, r"详情|详细信息|详细资料|具体信息", r"删除|取消|拨打|下单")
        yield "selection", choose(text, ONE, ALL)
        yield "entity_source", choose(text, labels[key], "|".join(v for k, v in labels.items() if k != key))
    elif expected.domain == "navigation":
        route_text = re.sub(r"(?:不用|别用|不使用|不要)(?:" + NAME + "|" + POINT + ")", "", text)
        yield "route", choose(route_text, ROUTE + r"|怎么走|如何走")
        if paths:
            slot, path = next(iter(paths.items()))
            use_name = path.endswith(".name")
            yield "selected_field", choose(text, NAME, POINT) if use_name else choose(text, POINT, NAME)
            yield "direction", direction(text, normalize(case.terms[expected.id][0]), slot == "destination")
            yield "selection", choose(text, ONE + r"|所选|选好|挑好")
        else:
            start, end = case.terms[expected.id]
            yield "origin", direction(text, normalize(start + "桥"), True)
            yield "destination", direction(text, normalize(end + "站"), False)
    elif expected.domain == "music":
        yield "search", choose(action_text, SEARCH, r"播放|下载|删除|商家|酒店")
        yield "song", choose(action_text, SONG)
        if any(t.domain == "weather" for t in source.values()):
            yield "control", control(text, bool(expected.depends_on))
        elif conditional:
            yield "control", FAIL
    elif expected.domain == "weather":
        yield "forecast", choose(text, WEATHER, r"删除|取消|保存|预订")
        if re.search(r"明天|后天|昨天|下周", text):
            yield "time", FAIL
    elif expected.domain == "local_life":
        yield "lookup", choose(text, SEARCH, r"详情|取消|删除|歌曲|音乐|天气")
    elif expected.domain == "planning":
        yield "list", choose(text, r"列出|列一下|查|看|显示|列举|展示|获取|列下", r"删除|取消|新增|创建")
        if "行程" in ref:
            yield "itineraries", choose(text, "行程", "提醒")
        else:
            yield "reminders", choose(text, "提醒|闹钟", "行程")
    else:
        yield "unsupported", UNKNOWN


def assess(case, raw, *, snapshots=None):
    try:
        plan = GoalPlan.model_validate_json(raw)
    except (ValueError, TypeError):
        return Assessment("invalid", UNKNOWN, UNKNOWN, "schema")
    if len(plan.tasks) != len(case.gold.tasks):
        return Assessment("count", UNKNOWN, UNKNOWN, "count")
    executed = execution_grade(plan, snapshots)
    reason = "entity"
    best = None
    for order in permutations(plan.tasks):
        pairs = list(zip(case.gold.tasks, order))
        if any(a.domain != b.domain for a, b in pairs):
            continue
        ids = {a.id: b.id for a, b in pairs}
        if any({ids[d] for d in a.depends_on} != set(b.depends_on) for a, b in pairs):
            if reason == "entity":
                reason = "dependency"
            continue
        if any({slot: ids[path.split(".")[0]] + "." + path.split(".", 1)[1]
                for slot, path in a.bind_slots.items()} != b.bind_slots for a, b in pairs):
            reason = "binding"
            continue
        issues = [(f"{a.id}.{label}", value) for a, b in pairs
                  for label, value in checks(case, a, normalize(b.query)) if value != PASS]
        sem = FAIL if any(v == FAIL for _, v in issues) else UNKNOWN if issues else PASS
        why = next((k for k, v in issues if v == sem), "")
        evidence = PASS if case.values else "not_applicable"
        for a, b in pairs:
            for field, path in b.bind_slots.items():
                state = case.states.get(a.bind_slots[field].split(".")[0])
                if not state or (a.id, field) not in case.values:
                    if evidence != FAIL:
                        evidence = UNKNOWN
                    continue
                try:
                    if resolve_binding(state, field, path) != case.values[a.id, field]:
                        evidence = FAIL
                except (ValueError, TypeError, KeyError):
                    evidence = FAIL
        execution = executed
        if executed == "verified":
            for a, b in pairs:
                for field in a.bind_slots:
                    if snapshots[b.id]["slots"][field] != case.values.get((a.id, field)):
                        execution = FAIL
        result = Assessment(PASS, sem, evidence, why or ("value" if evidence in (FAIL, UNKNOWN) else ""), execution)
        if sem == PASS:
            return result
        if best is None or sem == UNKNOWN:
            best = result
    return best or Assessment(reason, UNKNOWN, UNKNOWN, reason, executed)


def execution_grade(plan, snapshots):
    """Check trusted host checkpoints, never user or model assertions of success.

    This is an independent evidence channel, not a replacement for comparing
    the selected item to the user's target. Standalone controls need ordering
    evidence in addition to receipts.
    """
    from car_agent.execution_verification import verify_execution

    if snapshots is None:
        return "unobserved"
    if not isinstance(snapshots, dict) or set(snapshots) != {t.id for t in plan.tasks}:
        return UNKNOWN
    if not all(isinstance(s, dict) for s in snapshots.values()):
        return UNKNOWN
    for field in ("user_id", "session_id"):
        identities = {s[field] for s in snapshots.values() if isinstance(s.get(field), str)}
        if len(identities) > 1:
            return FAIL
    incomplete = False
    for task in plan.tasks:
        state = snapshots[task.id]
        if state.get("mode") == "demo":
            return "simulated"
        if (state.get("mode") != "live" or not state.get("action")
                or not state.get("user_id") or not state.get("session_id")):
            return UNKNOWN
        if state.get("status") != "completed" or state.get("domain") != task.domain:
            return FAIL
        if state.get("original_query") != task.query:
            return FAIL
        try:
            proof = verify_execution(state)
            if not proof["contract_valid"] or not proof["positive_result"]:
                return FAIL
            slots = state.get("slots", {})
            for field, path in task.bind_slots.items():
                actual = resolve_binding(snapshots[path.split(".")[0]], field, path)
                if (state.get("slot_sources", {}).get(field) != "predecessor_receipt"
                        or actual != slots.get(field)):
                    return FAIL
            operation = state.get("operation_result", {})
            if task.domain == "planning":
                if "details" in task.bind_slots:
                    if (state["action"] != "save_itinerary" or operation.get("details") != slots["details"]
                            or not state.get("operation_key")):
                        return FAIL
                elif "reminder_id" in task.bind_slots:
                    if (state["action"] != "cancel_reminder" or not state.get("operation_key")
                            or operation.get("reminder_id") != slots["reminder_id"]):
                        return FAIL
                elif state["action"] not in ("list_reminders", "list_itineraries"):
                    return UNKNOWN
                elif ("提醒" in task.query and state["action"] != "list_reminders"
                      or "行程" in task.query and state["action"] != "list_itineraries"):
                    return FAIL
            if set(task.depends_on) - {v.split(".")[0] for v in task.bind_slots.values()}:
                incomplete = True
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            return FAIL
    return UNKNOWN if incomplete else "verified"
