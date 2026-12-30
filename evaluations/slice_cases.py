"""Prospective, targeted contrasts for three candidate route changes only."""
from car_agent.task_planning import GoalPlan
from .memory_cases import CITIES, Case

TRACKS = "石阶的信 隔岸微光 南风邮局 柿子红了 夏夜归途 青石小巷 雨中灯塔 渡口晚钟 轻舟未远 玻璃海岸 白马过桥 风从北来".split()
COLLECTIONS = "海盐日记 春江归鸟 屋檐的雨 新街路口 湖畔白桦 松林清晨 问路的人 贝壳小镇 深巷茶香 萤火列车 夏天旧照 青柠汽水".split()
WAIT = (
    ("天气结果没回来也可以搜歌", "天气查成功了才搜歌"),
    ("请同时启动两项", "请先查天气，确认成功后才开始歌曲搜索"),
    ("歌曲检索是独立任务", "歌曲检索要以天气查询成功为前提"),
    ("天气和找歌并行即可", "等天气查到后，再着手找歌"),
    ("找歌不用等预报", "预报若没拿到就不要搜歌"),
    ("查询天气是否成功不影响搜歌", "只有天气查询成功才允许搜歌"),
    ("两个请求各办各的", "搜歌必须排在查天气成功之后"),
    ("别让天气的进度耽误歌曲检索，两项同时办", "拿到天气结果再进行歌曲检索"),
    ("哪怕天气查询失败，搜歌也照常进行", "天气查询失败就不要开始找歌"),
    ("不依赖天气就能开始找歌", "得先把天气查成功，才能开始找歌"),
    ("两项没有先后条件", "搜歌要等查天气成功才行"),
    ("不用等任何返回就能开始搜歌", "请等天气拿到结果再搜歌"),
)
SCOPE = (
    ("完整的搜索回执", "选中的那首歌"),
    ("搜到的所有曲目", "我自己挑中的单曲"),
    ("整张搜索清单", "我点选的那一条"),
    ("全部歌曲结果，不是其中一首", "选中的一首，不是整个列表"),
    ("检索返回的每一首", "到时我选定的那一首"),
    ("整个搜索列表", "由我确定的那首歌曲"),
    ("所有的候选歌曲", "我选中的单个候选"),
    ("这一整份歌单", "歌单里我点的那首"),
    ("完整列表，其他信息不必记", "选定的那一首，其他结果不要存"),
    ("所有结果，一个都别漏", "我最后挑的那项，别把整张列表加进去"),
    ("整份歌曲检索结果", "我选定的一首歌"),
    ("检索结果的全部内容", "我从中选出的那条记录"),
)
POSITIONS = ((4, 8), (7, 5), (6, 9), (8, 7), (5, 4), (9, 8),
             (4, 6), (9, 5), (7, 4), (5, 6), (6, 8), (9, 7))
CANCEL = (
    "从头数，取消排名第{}的提醒就好。", "返回的清单不要重排，撤销其中第{}项。",
    "只把排在第{}的提醒取消掉。", "接下来取消第{}项，其余按原计划。",
    "第一条的序号是1，我要删掉序号{}的提醒。", "按列出来的次序，给我移除第{}个。",
    "把第{}条标成取消，其他提醒不要改。", "请取消从上往下第{}个提醒。",
    "我只想撤掉清单里第{}则。", "不要按触发时间排序，就取消当前第{}项。",
    "照这个次序，把编号{}这条取消（第一项编号是1）。", "我要取消的提醒是按返回顺序排列的第{}个。",
)


def fresh_slice(topic, i, side):
    if not 0 <= i < 12 or side not in (0, 1):
        raise ValueError("Out of range")
    key = f"slice/{i}/{topic}/{side}"
    states, values = {}, {}
    first = dict(id="start")
    last = dict(id="finish", depends_on=["start"])
    if topic == "control":
        city, song = CITIES[i], TRACKS[i]
        first.update(query=f"查{city}天气", domain="weather")
        cue = "等查天气成功后再" if side else "独立地"
        last.update(domain="music", query=f"{cue}搜索歌曲《{song}》", depends_on=["start"] if side else [])
        heads = (f"查{city}天气并搜索歌曲《{song}》", f"一件事是搜歌《{song}》，另一件事是看{city}的天气",
                 f"帮我看一下{city}天气，另找歌曲《{song}》")
        request = heads[i % 3] + "。" + WAIT[i][side] + "。"
        terms = {"start": (city,), "finish": (song,)}
    elif topic == "scope":
        song = COLLECTIONS[i]
        first.update(domain="music", query=f"搜索歌曲《{song}》")
        path, what = ("selected", "选中的单首歌曲") if side else ("result", "完整歌曲列表")
        last.update(domain="planning", query=f"把{what}存入行程", bind_slots={"details": "start." + path})
        items = [dict(id=f"{i}-{k}", name=song+str(k)) for k in range(2)]
        receipt = dict(simulated=True, items=items)
        states["start"] = dict(mode="demo", slots={"selection": 1+i%2}, tool_result=receipt)
        values["finish", "details"] = items[i%2] if side else receipt
        templates = (f"搜索歌曲《{song}》。行程里请记下", f"帮我查首歌《{song}》，我想写进行程的是",
                     f"检索歌曲《{song}》，再往行程里登记")
        request = templates[i % 3] + SCOPE[i][side] + "。"
        terms = {"start": (song,), "finish": ()}
    elif topic == "ordinal":
        n = POSITIONS[i][side]
        word = str(n) if i%2 else "一二三四五六七八九"[n-1]
        first.update(domain="planning", query="列出提醒")
        last.update(domain="planning", query=f"取消第{word}个提醒",
                    bind_slots={"reminder_id": f"start.result.items.{n-1}.id"})
        rows = [dict(id=f"{i}-{j}") for j in range(9)]
        states["start"] = dict(mode="demo", slots={}, tool_result=dict(items=rows, simulated=True))
        values["finish", "reminder_id"] = rows[n-1]["id"]
        request = ("查出我的提醒列表。", "先让我看看现有提醒。", "先列出所有提醒。")[i%3] + CANCEL[i].format(word)
        terms = {"start": ("提醒",), "finish": ("取消",)}
    else:
        raise ValueError("Unsupported candidate")
    return Case(key, request, GoalPlan(tasks=[first, last]), terms, states, values)
