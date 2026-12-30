import pytest

from evaluations.panel_cases import fresh
from evaluations.panel_scope import reconsider


@pytest.mark.parametrize("topic,side,opposite,conflict", [
    ("chain", 0, "商家列表", "路线"),
    ("receipt", 0, "路线", "天气"),
    ("receipt", 1, "天气", "路线"),
    ("two_sources", 0, "商家", "歌曲"),
    ("two_sources", 1, "歌曲", "商家"),
    ("scope", 1, "全部结果", "选中的单曲"),
    ("scope", 0, "选中的那首", "整份检索结果"),
    ("archive_source", 0, "行程列表", "提醒列表"),
])
def test_distinct_exclusions_do_not_override_targets(topic, side, opposite, conflict):
    case = fresh(14, topic, side)
    for other, expected in ((opposite, True), (conflict, False), ("", False),
                            (opposite + "和" + conflict, False), ("其他条目", True)):
        plan = case.gold.model_copy(deep=True)
        plan.tasks[-1].query += "，不要保存" + other
        raw = plan.model_dump_json()
        assert case.grade(raw) == "semantic"
        assert reconsider(case, plan) == expected
        assert plan.model_dump_json() == raw
    bad = case.gold.model_copy(deep=True)
    bad.tasks[-1].query = f"不要保存{opposite}"
    assert not reconsider(case, bad)
