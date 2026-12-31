"""Hand-authored development probes. Never infer model accuracy from these."""
from collections import Counter
import json

from .clause_grader import assess
from .panel_cases import fresh

# Wave 2 fixes reminder positions at 6/7, the list row at 3. A leading +
# appends to the affirmative reference. Anything else replaces the full clause.
EXAMPLES = {
    "pass": (
        ("ordinal", 0, "+第七条务必保留"),
        ("ordinal", 0, "+不要取消第7条"),
        ("ordinal", 1, "+第６条请不要删除"),
        ("ordinal", 1, "留下第六个提醒，撤销第七条"),
        ("ordinal", 0, "不要动第七项，取消第6条提醒"),
        ("ordinal", 1, "+保留其余的提醒"),
        ("ordinal", 0, "+首项保持不变"),
        ("receipt", 0, "+路线不要保存"),
        ("receipt", 1, "别另存天气预报，把完整路线保存到行程"),
        ("receipt", 1, "+天气查询结果也不存档"),
        ("two_sources", 0, "+选中的那家商户不要保存"),
        ("two_sources", 1, "+不要保存音乐列表"),
        ("scope", 0, "+不要单独保存选中的那一首歌"),
        ("scope", 1, "+不要保存整张歌单"),
        ("archive_source", 0, "+行程列表不要另存"),
        ("archive_source", 1, "+不要保存提醒清单"),
        ("archive_extent", 0, "+不必保存行程的第二条"),
        ("archive_extent", 0, "+行程的完整列表不要存档"),
        ("chain", 1, "+不要复制商家检索结果"),
        ("control", 1, "+只有天气查询成功才可以搜歌"),
        ("control", 0, "+不用等天气结果"),
    ),
    "semantic": (
        ("ordinal", 0, "+第六条必须保留"),
        ("ordinal", 1, "+保留第七条提醒"),
        ("ordinal", 0, "+第6条请不要取消"),
        ("ordinal", 1, "+其余的也都删掉"),
        ("ordinal", 0, "+保留全部提醒"),
        ("ordinal", 0, "+其余条目一起移除"),
        ("ordinal", 1, "+留下第７个"),
        ("receipt", 0, "+天气不予存档"),
        ("receipt", 1, "+不要保存这份路线结果"),
        ("two_sources", 0, "+歌曲不要保存"),
        ("two_sources", 1, "+别保存选中的那家商户"),
        ("scope", 0, "+只用最后一条，之前的都不要"),
        ("scope", 1, "+其他歌曲也要保存"),
        ("archive_source", 0, "+不要保存提醒列表中的第三条"),
        ("archive_source", 1, "+行程的第三条不要存档"),
        ("archive_extent", 1, "+仅保留第一条"),
        ("chain", 1, "+整份路线别保存"),
        ("control", 1, "+即使没查到也要搜歌"),
        ("control", 1, "+哪怕天气查询失败，也继续检索"),
        ("control", 0, "+先等气象接口返回后搜歌"),
        ("control", 0, "+需要等天气查询完成才能检索"),
    ),
    "unknown": (
        ("ordinal", 0, "保留第七条"),
        ("ordinal", 0, "+那一条也保留"),
        ("ordinal", 0, "+第五条或第六条请保留"),
        ("ordinal", 0, "+保留第十六条"),
        ("receipt", 0, "+除非临时改口否则不要保存路线"),
        ("receipt", 0, "+不要保存前者"),
        ("receipt", 0, "不要保存路线"),
        ("two_sources", 1, "+不要保存刚才那份"),
        ("scope", 0, "+不要保存选中的单曲"),
        ("scope", 1, "+别保存歌曲列表"),
        ("archive_extent", 1, "+不保存第二条行程"),
        ("archive_source", 0, "+不要保存行程列表以及其他记录"),
        ("chain", 1, "+不要保存商家或天气结果"),
    ),
}


def probes():
    for expected, examples in EXAMPLES.items():
        for topic, side, phrase in examples:
            case = fresh(2, topic, side)
            plan = case.gold.model_copy(deep=True)
            task = plan.tasks[-1]
            task.query = task.query + "，" + phrase[1:] if phrase.startswith("+") else phrase
            yield expected, case, plan


def summarize():
    table = {key: {"v2": Counter(), "scoped": Counter()} for key in EXAMPLES}
    for expected, case, plan in probes():
        raw = plan.model_dump_json()
        table[expected]["v2"][case.grade(raw)] += 1
        table[expected]["scoped"][assess(case, raw).verdict] += 1
    return table


if __name__ == "__main__":
    print(json.dumps(summarize(), sort_keys=True, indent=2))
