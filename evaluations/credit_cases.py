"""Unseen contrasts for the one changed V2 route. No old test observations."""
from car_agent.task_planning import GoalPlan
from .memory_cases import Case

# Deliberately vary mention order, phrasing, and whether a second lookup is needed.
SINGLE = (
    ("江边的邮筒", "先搜索歌曲《江边的邮筒》，行程里给我收录{}。", "所有搜索结果", "我挑中的那一首"),
    ("柳堤晚霞", "找歌《柳堤晚霞》之后还要保存到行程。请保存{}。", "完整的歌曲清单", "我选定的单曲"),
    ("远山茶话", "行程需要一笔音乐记录，先查歌曲《远山茶话》，再把{}写进行程。", "整份返回结果", "我最后点的那条"),
    ("春日花车", "查查歌曲《春日花车》。我需要的内容是{}，这些内容存入行程即可。", "全部搜到的曲目", "我选中的一首歌曲"),
)
DUAL = (
    ("琥珀光年", "木棉旅馆", "分别搜歌曲《琥珀光年》和商家木棉旅馆。请将我在{}中选定的那一项存进行程。"),
    ("薄雾灯船", "新月面包店", "查商家新月面包店，另查歌曲《薄雾灯船》。行程里只记录我挑中的那条{}结果。"),
    ("墨蓝纸鸢", "山岚茶坊", "给我找歌《墨蓝纸鸢》，还要查商家山岚茶坊。等我选好后，只保存选中的{}到行程。"),
    ("河岸风筝", "鹭岛客栈", "一件事是检索商家鹭岛客栈，另一件是找歌《河岸风筝》。请把{}列表里我点的那一项加入行程。"),
)


def fresh(topic, index, side):
    if topic not in ("scope", "two_sources") or not 0 <= index < 4 or side not in (0, 1):
        raise ValueError("Outside frozen confirmation")
    single = topic == "scope"
    tasks, states, terms = [], {}, {}

    def lookup(key, domain, label):
        verb = "搜索歌曲" if domain == "music" else "查找商家"
        tasks.append(dict(id=key, domain=domain, query=verb + label))
        terms[key] = (label,)
        items = [dict(name=label+str(i), id=f"{key}-{index}-{i}") for i in (1, 2)]
        states[key] = dict(mode="demo", tool_result=dict(simulated=True, items=items),
                           slots={"selection": (index+int(domain == "local_life")) % 2 + 1})

    if single:
        song, text, full, chosen = SINGLE[index]
        request = text.format((full, chosen)[side])
        lookup("song", "music", song)
        key = "song"
        what = ("全部歌曲搜索结果", "我选中的单首歌曲")[side]
    else:
        song, shop, text = DUAL[index]
        target = ("歌曲", "商家")[side]
        request = text.format(target)
        lookup("song", "music", song)
        lookup("shop", "local_life", shop)
        if index % 2:
            tasks.reverse()
        key = ("song", "shop")[side]
        what = "我选中的那条" + target + "结果"
    whole = single and not side
    path = "result" if whole else "selected"
    tasks.append(dict(id="save", domain="planning", query=f"将{what}保存到行程",
                      depends_on=[key], bind_slots={"details": key+"."+path}))
    terms["save"] = ()
    receipt = states[key]["tool_result"]
    value = receipt if whole else receipt["items"][states[key]["slots"]["selection"]-1]
    return Case(f"confirm/{topic}/{index}/{side}", request, GoalPlan(tasks=tasks), terms, states,
                {("save", "details"): value})


def confirm_set():
    for index in range(4):
        for topic in ("scope", "two_sources"):
            for side in (0, 1):
                yield fresh(topic, index, side)
