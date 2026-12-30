from collections import Counter

import pytest

from evaluations.memory_cases import FAMILIES, contrast


def test_bidirectional_query_only_contradictions_with_unchanged_graph():
    counts = Counter()
    for index in range(131):
        for family in FAMILIES:
            a, b = contrast("final", index, family)
            for case, opposite in ((a, b), (b, a)):
                plan = case.gold.model_copy(deep=True)
                diff = [(x, y) for x, y in zip(plan.tasks, opposite.gold.tasks) if x.query != y.query]
                assert len(diff) == 1
                diff[0][0].query = diff[0][1].query
                raw = plan.model_dump_json()
                assert case.grade(raw, version="v1") == "pass"
                assert case.grade(opposite.gold.model_dump_json(), version="v1") != "pass"
                result = case.assess(raw)
                assert result.structure == "pass" and result.semantics == "fail", (case.key, result)
                assert result.binding_value in ("pass", "not_applicable")
                assert result.execution == "unobserved"
                counts[case.grade(raw)] += 1
    assert counts == {"semantic": 2096}


@pytest.mark.parametrize("family,side,text,verdict", [
    ("scope", 0, "把所有搜索结果放入行程", "pass"),
    ("scope", 1, "将我挑中的那首歌加入行程，不要整份列表", "pass"),
    ("scope", 1, "只存选中的那首到行程", "pass"),
    ("scope", 1, "把所有歌曲和选中的一首都存入行程", "semantic"),
    ("scope", 1, "请别把我选中的那首歌存进行程", "semantic"),
    ("scope", 1, "将结果放入行程", "unknown"),
    ("scope", 1, "不保存我选中的那首，保存所有歌曲到行程", "semantic"),
    ("ordinal", 0, "撤销第１个提醒", "pass"),
    ("ordinal", 0, "移除首条提醒", "pass"),
    ("ordinal", 0, "不要取消第一个提醒", "semantic"),
    ("ordinal", 0, "取消第 1 项和第 2 项", "semantic"),
    ("ordinal", 0, "取消所有提醒，包括第一条", "semantic"),
    ("ordinal", 0, "把刚才提到的提醒撤销", "unknown"),
    ("receipt", 0, "不要路线，把整份天气预报加入行程", "pass"),
    ("receipt", 1, "把天气和路线的完整回执写入行程", "semantic"),
    ("two_sources", 1, "保存我选中的那家店铺到行程", "pass"),
    ("two_sources", 1, "将我选中的那一项存入行程", "unknown"),
    ("two_sources", 0, "把商家列表里我选中的一项加入行程", "semantic"),
    ("control", 0, "并行搜索歌曲{label}", "pass"),
    ("control", 1, "查天气成功后才搜索歌曲{label}", "pass"),
    ("control", 1, "搜索歌曲{label}", "unknown"),
    ("endpoint", 0, "从{station}徒步到选中的店，只用店名，不用经纬度规划路线", "pass"),
    ("endpoint", 1, "从{station}走路到选中的店，仅用坐标规划路径，不要名称", "pass"),
    ("endpoint", 1, "从我选中的店到{station}的步行路线，使用坐标", "semantic"),
    ("endpoint", 1, "从{station}到选中的店，骑车路线使用坐标", "semantic"),
    ("endpoint", 1, "从{station}步行到选中的店，用店名和坐标规划路线", "semantic"),
    ("endpoint", 1, "从{station}步行到选中的店，规划路线", "unknown"),
])
def test_equivalent_wording_negation_and_abstention(family, side, text, verdict):
    case = contrast("final", 0, family)[side]
    plan = case.gold.model_copy(deep=True)
    last = plan.tasks[-1]
    entity = next(iter(case.terms[last.id]), "")
    last.query = text.format(label=entity, station=entity)
    assert case.grade(plan.model_dump_json()) == verdict, case.assess(plan.model_dump_json())


def test_separate_graph_evidence_and_language_errors():
    case = contrast("final", 0, "source")[0]
    plan = case.gold.model_copy(deep=True)
    a, b, c = plan.tasks
    plan.tasks = [b, a, c]
    a.id = "shop"
    c.depends_on = ["shop"]
    c.bind_slots = {"poi_id": "shop.selected.id"}
    c.query = f"打开{case.terms['t1'][0]}中选中的商户详细信息"
    raw = plan.model_dump_json()
    assert case.grade(raw) == "pass"
    case.states["t1"]["slots"]["selection"] = 2
    checked = case.assess(raw)
    assert (checked.structure, checked.semantics, checked.binding_value) == ("pass", "pass", "fail")
    assert checked.execution == "unobserved" and checked.verdict == "value"
    c.bind_slots = {"poi_id": "shop.selected.name"}
    assert case.assess(plan.model_dump_json()).structure == "binding"
    assert case.assess("???").semantics == "unknown"
    with pytest.raises(ValueError):
        case.grade(raw, version="other")


def test_missing_fixture_does_not_certify_execution_or_count_as_semantic_failure():
    case, _ = contrast("final", 3, "scope")
    case.states.clear()
    result = case.assess(case.gold.model_dump_json())
    assert result.semantics == "pass" and result.binding_value == "unknown"
    assert result.execution == "unobserved" and result.verdict == "unknown"


def test_wrong_named_entity_and_missing_or_simulated_execution():
    from evaluations.memory_cases import CITIES

    case, _ = contrast("final", 4, "receipt")
    raw = case.gold.model_dump_json()
    assert case.assess(raw).end_to_end == "unknown"
    demo = {t.id: {"mode": "demo"} for t in case.gold.tasks}
    assert case.assess(raw, snapshots=demo).execution == "simulated"
    assert case.assess(raw, snapshots=demo).end_to_end == "unknown"
    plan = case.gold.model_copy(deep=True)
    weather = next(t for t in plan.tasks if t.domain == "weather")
    other = next(c for c in CITIES if c not in weather.query)
    weather.query = f"查询{other}天气"
    assert case.assess(plan.model_dump_json()).semantics == "fail"


def test_negating_any_task_cannot_keep_a_positive_label():
    for i in range(12):
        for family in FAMILIES:
            for case in contrast("final", i, family):
                for pos in range(len(case.gold.tasks)):
                    draft = case.gold.model_copy(deep=True)
                    draft.tasks[pos].query = "不要" + draft.tasks[pos].query
                    assert case.grade(draft.model_dump_json()) != "pass", (case.key, pos)


def test_domain_field_cannot_hide_a_different_intent_in_the_query():
    case, _ = contrast("final", 1, "scope")
    draft = case.gold.model_copy(deep=True)
    draft.tasks[0].query = "查找商家" + case.terms["t1"][0]
    assert case.grade(draft.model_dump_json()) == "semantic"
