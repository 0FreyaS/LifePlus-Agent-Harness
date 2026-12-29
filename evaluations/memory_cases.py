"""Synthetic contrasts. No provider responses or user history enter the fixtures."""
from dataclasses import dataclass
from itertools import permutations

from car_agent.bindings import resolve_binding
from car_agent.task_planning import GoalPlan

FAMILIES = ("scope", "endpoint", "receipt", "ordinal", "source", "control",
            "two_sources", "chain")
CITIES = "泉州 嘉兴 南通 扬州 桂林 福州 重庆 长沙 海口 金华 惠州 长春".split()
INTRO = ("麻烦处理这些事", "帮我安排一下", "今天有几个请求", "请分别处理", "我想这样安排", "劳驾办几件事")
TEST_INTRO = ("请按以下要求办", "出门前帮个忙", "我需要这几件事", "帮我处理一下这些需求")
LABELS = "石榴 银杏 海风 白鹭 溪水 云朵 山谷 竹影 茶花 月光 枫叶".split()


@dataclass(frozen=True)
class Case:
    key: str
    request: str
    gold: GoalPlan
    terms: dict
    states: dict
    values: dict

    def grade(self, raw: str) -> str:
        try:
            plan = GoalPlan.model_validate_json(raw)
        except ValueError:
            return "invalid"
        if len(plan.tasks) != len(self.gold.tasks):
            return "count"
        reason = "entity"
        for tasks in permutations(plan.tasks):
            pairs = list(zip(self.gold.tasks, tasks))
            if any(a.domain != b.domain or any(t not in b.query for t in self.terms[a.id])
                   for a, b in pairs):
                continue
            ids = {a.id: b.id for a, b in pairs}
            if any(sorted(ids[d] for d in a.depends_on) != sorted(b.depends_on) for a, b in pairs):
                reason = "dependency"
                continue
            if any({k: ids[v.split('.')[0]] + '.' + v.split('.', 1)[1]
                    for k, v in a.bind_slots.items()} != b.bind_slots for a, b in pairs):
                reason = "binding"
                continue
            for a, b in pairs:
                for slot, path in b.bind_slots.items():
                    state = self.states[a.bind_slots[slot].split('.')[0]]
                    try:
                        if resolve_binding(state, slot, path) != self.values[a.id, slot]:
                            return "value"
                    except ValueError:
                        return "value"
            return "pass"
        return reason


def contrast(split: str, index: int, family: str):
    if split not in ("teach", "check", "final") or index < 0 or family not in FAMILIES:
        raise ValueError("Unknown case")
    if split != "final" and family in FAMILIES[6:]:
        raise ValueError("Held out structure")
    return tuple(_case(split, index, family, side) for side in range(2))


def _case(split, index, family, side):
    test = split == "final"
    n = 8 * (3 * index + ("teach", "check", "final").index(split)) + FAMILIES.index(family)
    label = LABELS[(index + n) % len(LABELS)] + str(n)
    city = CITIES[(index + n) % len(CITIES)]
    tasks, states, terms, values = [], {}, {}, {}

    def add(domain, query, *words, receipt=None, selection=None, after=None, bindings=None):
        name = f"t{len(tasks)+1}"
        task = dict(id=name, domain=domain, query=query, depends_on=[after] if after else [], bind_slots={})
        for field, (source, path, expected) in (bindings or {}).items():
            if source not in task["depends_on"]:
                task["depends_on"].append(source)
            task["bind_slots"][field] = source + "." + path
            values[name, field] = expected
        tasks.append(task)
        terms[name] = words
        states[name] = dict(mode="demo", tool_result=receipt, slots={"selection": selection})
        return name

    def lookup(title, music=False):
        items = [dict(id=f"{title}-{i}", name=title + str(i), location=f"120.{n}{i},31.2")
                 for i in (1, 2)]
        result = dict(items=items, simulated=True)
        action = ("搜一下" if test else "查找") + ("歌曲" if music else "商家")
        source = add("music" if music else "local_life", action + title, title,
                     receipt=result, selection=index % 2 + 1)
        return source, items[index % 2], result

    def weather():
        result = dict(city=city, day_weather="晴", simulated=True)
        source = add("weather", f"看看{city}的天气" if test else f"查{city}天气", city, receipt=result)
        return source, "result", result

    def save(what, binding):
        query = f"行程里请记下{what}" if test else f"把{what}存入行程"
        add("planning", query, bindings={"details": binding})

    if family in ("scope", "two_sources"):
        sources = [lookup(label + "之歌", True)]
        if family == "two_sources":
            sources.append(lookup(label + "店"))
            source, selected, result = sources[side]
            what = ("歌曲", "商家")[side] + "中我选定的那一项"
            single = True
        else:
            source, selected, result = sources[0]
            what = (("所有搜到的歌曲", "仅我挑中的那首") if test else ("整份检索结果", "我选中的单首歌曲"))[side]
            single = side
        save(what, (source, "selected", selected) if single else (source, "result", result))
    elif family in ("endpoint", "chain"):
        source, selected, _ = lookup(label + "茶馆")
        field = ("name", "location")[side]
        cue = (("店名", "经纬度") if test else ("名称", "坐标"))[side]
        route = dict(duration_s=n + 300, distance_m=n + 500)
        station = city + "站"
        end = index % 2 == 0
        query = f"从{station}到我选的店" if end else f"从我选的店到{station}"
        nav = add("navigation", f"单独规划{query}的步行路线，所选店只用{cue}", station,
                  receipt=dict(route_result=route, simulated=True),
                  bindings={"destination" if end else "origin": (source, "selected." + field, selected[field])})
        if family == "chain":
            save("完整步行路线", (nav, "route", route))
    elif family == "receipt":
        forecast = weather()
        route = dict(duration_s=n + 100, distance_m=n + 200)
        nav = add("navigation", f"规划从{label}桥到{city}站的路线", label, city,
                  receipt=dict(route_result=route, simulated=True))
        save(("完整天气结果", "完整路线结果")[side], (forecast, (nav, "route", route))[side])
    elif family == "ordinal":
        items = [dict(id=f"r{n}-{i}") for i in range(5)]
        source = add("planning", "查看提醒列表" if test else "列出提醒", "提醒", receipt=dict(items=items))
        pos = (index + 2 * side) % 5
        ordinal = "一二三四五"[pos]
        add("planning", f"取消其中第{ordinal}条", "取消",
            bindings={"reminder_id": (source, f"result.items.{pos}.id", items[pos]["id"])})
    elif family == "source":
        titles = (label + "面馆", label + "书店")
        source, selected, _ = [lookup(t) for t in titles][side]
        add("local_life", f"查看我在{titles[side]}结果中选的商家详情", "详情",
            bindings={"poi_id": (source, "selected.id", selected["id"])})
    else:
        source, _, _ = weather()
        cue = (("不必等天气结果", "只有天气查成功才") if test else ("独立地", "等天气查询成功后再"))[side]
        add("music", cue + "搜歌曲" + label, label, after=source if side else None)
    intro = TEST_INTRO[index % len(TEST_INTRO)] if test else INTRO[(index * 2 + (split == "check")) % len(INTRO)]
    request = intro + (f"（清单{n}）" if family == "ordinal" else "") + "：" + "；".join(t["query"] for t in tasks)
    return Case(f"{split}/{index}/{family}/{side}", request, GoalPlan(tasks=tasks), terms, states, values)
