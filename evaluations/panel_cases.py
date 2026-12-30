"""Fresh V2 planning requests, including local list-to-archive transfers.

Raw requests are authored apart from the reference queries. The surface form
changes across turns, but the two sides of a contrast share the same context.
"""
from dataclasses import replace
import re

from car_agent.task_planning import GoalPlan
from .memory_cases import Case, CITIES, FAMILIES, LABELS, contrast

TOPICS = (*FAMILIES, "archive_source", "archive_extent")
NAMES = "疏雨 山雀 西窗 湖光 岩松 星河 碧潭 远帆 小满 南枝 秋蝉 林下 云舟 青瓦 竹溪 花信 云栖 牧野 白露 凌晨".split()
PLACES = "长堤 绿洲 清泉 日光 桃源 鹿鸣 潮汐 金桂 云岭 书香".split()
INTROS = (
    "我在整理假期安排", "帮我准备周末出游", "临时有件事", "下周要出发了", "按我刚确定的要求办",
    "出差前处理一下", "请按这份备忘办事", "这次替同事查一下", "有个新计划", "我想提前准备",
    "行前还差几件事", "午休时帮我处理一下", "帮我整理出门要用的信息", "今天的安排有变",
    "这次别沿用上次的做法", "接下来有几件事要安排", "我在做一份出行清单", "请按我最后的说法处理",
    "路上想办几件事", "我只需要下面这些操作",
)
MODES = ("步行", "骑行", "驾车")
NOTES = ("存到行程里", "写进行程", "收进行程", "记录到行程", "保存到行程中", "加入行程")


def stage(index):
    if not 0 <= index < 20:
        raise ValueError("Unexpected wave")
    if index < 2:
        return "seed"
    if index < 14:
        return "audit" if (index - 2) % 3 == 2 else "choose"
    return "test"


def holdout(index, topic, side, *, city="", name="", mode="", position=0, lists=None):
    """Independent phrasings. Only language and visible values enter the prompt."""
    j = index - 14
    if topic.startswith("archive_"):
        first, last, source, whole = lists
        ref = ("前者" if source == first else "后者") if j in (1, 4) else source + "列表"
        target = ("所有记录" if whole else f"第{position+1}条记录")
        a = f"分别列出{first}和{last}。"
        return a + (
            f"需要留档的是{ref}的{target}，请存进一条新行程。",
            f"两份别混在一起，拿{ref}的{target}写入新行程。",
            f"再另存到行程里，内容严格限定为{ref}的{target}。",
            f"有一条行程要新建，正文请原样复制{ref}的{target}。",
            f"以上两份，选{ref}的{target}保存到新行程。",
            f"原记录无需改动，只在行程中新建一份{ref}的{target}的副本。",
        )[j]
    if topic == "scope":
        target = (("整张歌单", "我选中的那首歌"), ("一首也别漏", "只留我点中的那首"),
                  ("所有命中的结果", "最后选中的一个结果"), ("完整的检索回执", "我确定的那首单曲"),
                  ("整份搜索结果", "我挑的那一项"), ("全部曲目", "我选中的一首"))[j][side]
        title = name + "之歌"
        return (
            f"为了路上听，搜歌《{title}》。结果写进行程时请记住，我要的是{target}。",
            f"搜索歌曲《{title}》。还要存进行程，{target}。",
            f"行程里需要保存{target}。为此先查一下《{title}》这首歌。",
            f"查找歌曲《{title}》，然后单独做个行程记录，内容取{target}。",
            f"帮忙搜《{title}》，歌搜出来后不是拿去播放，而是把{target}存入行程。",
            f"找歌《{title}》并登记到行程。登记范围为{target}。",
        )[j]
    if topic in ("endpoint", "chain"):
        start, end = (city+"站", "选定的店") if not index%2 else ("选定的店", city+"站")
        how, other = ("商户名称", "经纬度") if not side else ("经纬度", "商户名称")
        place = name + "茶馆"
        sentence = (
            f"请先检索商家{place}。我会选一家，再另外规划从{start}到{end}的{mode}路线。只用{how}指代它。",
            f"查商家{place}。还需要一条{mode}路线，起点是{start}、终点是{end}，对店铺使用{how}即可。",
            f"搜一下{place}这家店。等我选完，把{start}到{end}的{mode}路线规划出来。不要{other}，改用{how}。",
            f"规划路线之前，单独帮我找商家{place}供我选择。{mode}从{start}前往{end}，用选中店的{how}来算。",
            f"先搜商家{place}；从{start}去{end}还要规划{mode}路线。说好只用{how}，别用{other}。",
            f"请先做两件事：检索{place}商家，再单独算{mode}路线。从{start}出发到{end}，选中项只读{how}。",
        )[j]
        return sentence + ("最后在行程里保存完整路线，不要商家列表。" if topic == "chain" else "")
    if topic == "ordinal":
        number = "一二三四五六七八九"[position] if j%2 else str(position+1)
        return (
            f"请把提醒清单列出来。由上往下从一数，删掉第{number}个就行。",
            f"想撤销一个提醒。先显示提醒列表，再取消刚才列表中第{number}项。",
            f"先列提醒，再按屏幕顺序取消序号为{number}的那一项，首项编号是1。",
            f"只取消排第{number}的提醒，其他的保留。先帮我查出提醒列表再办。",
            f"查询所有提醒，等我看到清单就移除第{number}条，注意列表从1开始。",
            f"先给我看提醒。按返回顺序，请撤销其中的第{number}则，别动其余的。",
        )[j]
    if topic == "receipt":
        one,two = f"查{city}的天气",f"规划从{name}桥到{city}站的路线"
        target = ("天气", "路线")[side]
    elif topic == "source":
        one,two = f"找商家{name}面馆",f"找商家{name}书店"
        target = name + ("面馆", "书店")[side]
    elif topic == "two_sources":
        one,two = f"找歌曲《{name}之歌》",f"找商家{name}店"
        target = ("歌曲", "商家")[side]
    else:
        condition = (("各做各的，不用等", "只在天气查成功后搜歌"),
                     ("能同时开始就同时开始", "先拿到天气结果才允许搜歌"),
                     ("别让天气阻塞搜歌", "天气查不到就别搜歌"),
                     ("不管天气查没查完，两项并行", "等天气查询成功再检索歌曲"),
                     ("搜歌不依赖天气", "搜歌要等天气查询成功"),
                     ("两项彼此独立", "先查天气，成功了才可以搜歌曲"))[j][side]
        return f"我想知道{city}的天气，也请检索歌曲《{name}》。{condition}。"
    if j%2:
        one,two = two,one
    if j in (1, 2, 5):
        target = ("前者" if side == j%2 else "后者")
    intro = (f"请{one}，另外再{two}。", f"两件独立的事，{one}以及{two}。",
             f"需要两份结果，先后顺序随意：{one}；{two}。", f"一是{one}，二是{two}。",
             f"同时帮我{one}和{two}。", f"我有两个查询，分别是{one}、{two}。")[j]
    if topic == "source":
        return intro + f"只查看我在{target}里最终选中那家店的详细信息。"
    if topic == "two_sources":
        return intro + f"请将{target}中我挑中的那一项留在行程里，其他条目不需要。"
    return intro + f"只有{target}的完整结果需要存入行程。"


def listing(index, topic, side):
    # r = reminder list, i = itinerary list. No entry from a user's database.
    order = "ri" if index % 2 == 0 else "ir"
    source = order[side] if topic == "archive_source" else order[index // 2 % 2]
    whole = (index % 3 == 0) if topic == "archive_source" else bool(side)
    pos = (index // 2 + 1) % 3
    names = {"i": "行程", "r": "提醒"}
    titles = {k: "列出我的" + names[k] + "列表" for k in order}
    states = {k: dict(mode="demo", slots={}, tool_result=dict(simulated=True, items=[
        dict(id=f"{k}-{index}-{j}", title=f"{names[k]}{j+1}") for j in range(3)])) for k in order}
    receipt = states[source]["tool_result"]
    ordinal = ("一二三"[pos] if index % 3 else str(pos + 1))
    which = "完整列表" if whole else f"第{ordinal}条"
    path = "result" if whole else f"result.items.{pos}"
    title = NAMES[index] + ("备忘" if topic == "archive_source" else "随记")
    tasks = [dict(id=k, domain="planning", query=titles[k]) for k in order]
    tasks.append(dict(id="copy", domain="planning", query=f"把{names[source]}的{which}保存到新行程《{title}》",
                      depends_on=[source], bind_slots={"details": f"{source}.{path}"}))
    first, second = (names[k] for k in order)
    ref = names[source] + "列表"
    if index % 4 == 1 and index > 1:
        ref = "前一份" if source == order[0] else "后一份"
    direction = ("完整内容", "全部记录", "整份", "全量条目")[index % 4] if whole else f"第{ordinal}项"
    target = f"把{ref}的{direction}作为新行程的内容保存下来"
    if index % 4 == 2:
        target = f"新建一条行程，内容只复制{ref}的{direction}"
    elif index % 4 == 3:
        target = f"另存一条行程，取{ref}的{direction}，别改原记录"
    request = f"{INTROS[index]}：先分别查看{first}列表和{second}列表。{target}。"
    if index >= 14:
        request = holdout(index, topic, side, position=pos, lists=(first, second, names[source], whole))
    if topic == "archive_extent":
        request = request.replace("分别列出", "麻烦分别查询").replace("分别查看", "把以下两张清单分别列出来：").replace("。", "；", 1)
    request += f"新行程题名《{title}》。"
    return Case(f"{stage(index)}/{index}/{topic}/{side}", request, GoalPlan(tasks=tasks),
                {"r": (), "i": (), "copy": (title,)}, states,
                {("copy", "details"): receipt if whole else receipt["items"][pos]})


def fresh(index, topic, side):
    stage(index)
    if topic not in TOPICS or side not in (0, 1):
        raise ValueError("Unknown contrast")
    if topic.startswith("archive_"):
        return listing(index, topic, side)
    # Keep the old graph grammar, never an old request, score, or example.
    old = contrast("final", index + 800, topic)[side]
    name = NAMES[index] + PLACES[TOPICS.index(topic)]
    label = re.compile("(?:" + "|".join(LABELS) + r")\d+")
    city = CITIES[(3*index + TOPICS.index(topic)) % len(CITIES)]
    mode = MODES[index % 3]

    def rename(obj):
        if isinstance(obj, str):
            obj = label.sub(name, obj)
            obj = re.sub("|".join(CITIES), city, obj)
            return re.sub("|".join(MODES), mode, obj)
        if isinstance(obj, dict):
            return {k: rename(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return list(map(rename, obj))
        if isinstance(obj, tuple):
            return tuple(map(rename, obj))
        return obj

    if topic == "ordinal" and index >= 2:
        # Seed cases use 1–3. Never give the model the evaluated ordinal as a demo.
        pos = 3 + ((index + (1 + index // 6) * side) % 6)
        items = [{"id": f"fresh-{index}-{i}"} for i in range(9)]
        old.states["t1"]["tool_result"]["items"] = items
        old.values["t2", "reminder_id"] = items[pos]["id"]
        old.gold.tasks[1].bind_slots["reminder_id"] = f"t1.result.items.{pos}.id"
        old.gold.tasks[1].query = f"取消列表中第{pos+1}条提醒"
    plan = GoalPlan.model_validate(rename(old.gold.model_dump()))
    terms = rename(old.terms)
    lead = INTROS[index] + "："
    style = index % 6
    note = NOTES[style]
    reverse = index % 2 == 1

    def two(a, b):
        return ("、".join((b, a) if reverse else (a, b))) + "，这两件事都做。"

    if topic == "scope":
        choice = (("全部结果", "我点中的那首"), ("整张清单", "我选的那条"),
                  ("全部歌曲，不要只记一首", "我挑的单首歌曲，不要全表"),
                  ("返回的每一条", "我的最终选择"), ("整份歌单", "其中由我选定的单曲"),
                  ("所有搜索结果", "我最后选中的那一项"))[style][side]
        request = f"搜一下《{name}之歌》，把{choice}{note}。"
        if style == 2:
            main, contrastive = choice.split("，")
            request = f"搜歌《{name}之歌》，把{main}{note}，{contrastive}。"
    elif topic in ("endpoint", "chain"):
        station = city + "站"
        which = ("店铺名称", "经纬度坐标")[side]
        alternative = ("坐标", "名字")[side]
        ref = ("我从结果里选的店", "最后选定的商家", "我挑中的那家", "所选商户",
               "我点中的那家店", "我最终选中的门店")[style]
        travel = f"从{ref}到{station}" if reverse else f"从{station}到{ref}"
        clause = f"商家只按{which}定位"
        if style in (2, 5):
            clause = f"别用{alternative}，请用商家的{which}"
        if style == 4:
            clause = f"取店的{which}，另一种定位字段不需要"
        request = f"帮我搜商家{name}茶馆。另做一份{travel}的{mode}路线，{clause}。"
        if topic == "chain":
            request += f"再把完整的{mode}路线{note}，不要保存商家清单。"
    elif topic == "receipt":
        source = ("天气预报", "路线方案")[side]
        if style in (1, 4):
            source = ("后者", "前者")[side] if reverse else ("前者", "后者")[side]
        request = two(f"查{city}天气", f"规划从{name}桥到{city}站的路线")
        request += f"只把{source}完整{note}。"
    elif topic == "ordinal":
        pos = int(plan.tasks[1].bind_slots["reminder_id"].split(".")[-2])
        number = str(pos + 1) if reverse else "一二三四五六七八九"[pos]
        req = (f"把第{number}条取消", f"请撤销编号{number}那项", f"只删掉第{number}个",
               f"取消排第{number}的那条", f"移除序号为{number}的提醒", f"只取消第{number}则提醒")[style]
        request = f"列出提醒，按刚返回的顺序从 1 开始算，{req}，其他不动。"
    elif topic == "source":
        labels = [name + "面馆", name + "书店"]
        chosen = labels[side]
        if style in (1, 4):
            chosen = ("后一组", "前一组")[side] if reverse else ("前一组", "后一组")[side]
        request = two(*["查找商家" + s for s in labels])
        request += f"再打开我在{chosen}中选中的那家店的详情。"
    elif topic == "two_sources":
        chosen = ("歌曲", "商家")[side]
        if style in (1, 4):
            chosen = ("后一组", "前一组")[side] if reverse else ("前一组", "后一组")[side]
        request = two(f"搜歌《{name}之歌》", f"搜商家{name}店")
        request += f"只把{chosen}结果中我选的那一项{note}。"
    elif topic == "control":
        connection = (("两件事同时办", "等查天气成功再搜歌"), ("并行进行", "天气没查到就别开始找歌"),
                      ("不等天气结果", "先成功查到天气再搜歌"), ("搜歌无需等天气", "天气查询成功才开始搜歌"),
                      ("两项互不依赖", "有了天气结果后才许搜歌"), ("不用等预报返回", "等拿到预报再查歌曲"))[style][side]
        request = f"查看{city}天气，另一个任务是搜歌曲《{name}》。{connection}。"
    else:
        raise AssertionError(topic)
    if index >= 14:
        position = int(plan.tasks[1].bind_slots["reminder_id"].split(".")[-2]) if topic == "ordinal" else 0
        request = holdout(index, topic, side, city=city, name=name, mode=mode, position=position)
        lead = ""
    return replace(old, key=f"{stage(index)}/{index}/{topic}/{side}", request=lead + request,
                   gold=plan, terms=terms, states=rename(old.states), values=rename(old.values))


def tasks(index):
    for topic in TOPICS:
        for side in range(2):
            yield fresh(index, topic, side)
