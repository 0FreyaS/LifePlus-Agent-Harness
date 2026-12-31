from dataclasses import replace

from evaluations.clause_challenge import probes, summarize
from evaluations.clause_grader import assess
from evaluations.memory_cases import FAMILIES, contrast
from evaluations.panel_cases import fresh, tasks


def _reverse(plan):
    draft = plan.model_copy(deep=True)
    names = {t.id: f"step{10+i}" for i, t in enumerate(draft.tasks)}
    draft.tasks.reverse()
    for task in draft.tasks:
        task.id = names[task.id]
        task.depends_on = [names[d] for d in task.depends_on]
        task.bind_slots = {k: names[path.split(".")[0]] + "." + path.split(".", 1)[1]
                           for k, path in task.bind_slots.items()}
    return draft.model_dump_json()


def test_paired_clause_reading_is_order_independent_and_leaves_v2_unchanged():
    counts = summarize()
    assert counts["semantic"]["v2"]["pass"] == 10
    assert counts["pass"]["v2"]["semantic"] == 17
    for expected, case, plan in probes():
        raw = plan.model_dump_json()
        prior = case.assess(raw)
        for candidate in (raw, _reverse(plan)):
            judgement = assess(case, candidate)
            assert judgement.verdict == expected, (case.key, plan.tasks[-1].query)
            assert (judgement.structure, judgement.binding_value, judgement.execution) == (
                prior.structure, prior.binding_value, prior.execution)
        assert prior == case.assess(raw)


def test_prior_opposite_queries_stay_rejected_and_gold_stays_valid():
    count = 0
    for index in range(131):
        for topic in FAMILIES:
            pair = contrast("final", index, topic)
            for case, opposite in zip(pair, pair[::-1]):
                assert assess(case, case.gold.model_dump_json()).verdict == "pass"
                draft = case.gold.model_copy(deep=True)
                (target, other), = [(a, b) for a, b in zip(draft.tasks, opposite.gold.tasks, strict=True)
                                    if a.query != b.query]
                target.query = other.query
                assert assess(case, _reverse(draft)).verdict != "pass", (case.key, target)
                count += 1
    assert count == 2096
    for wave in range(14):
        for case in tasks(wave):
            assert assess(case, _reverse(case.gold)).verdict == "pass"


def test_filtering_cannot_repair_other_errors_or_manufacture_a_receipt():
    case = fresh(2, "ordinal", 0)
    p = case.gold.model_copy(deep=True)
    p.tasks[-1].query += "，保留第七项"
    raw = p.model_dump_json()
    assert case.grade(raw) == "semantic"
    assert assess(case, raw).end_to_end == "unknown"
    demo = {t.id: {"mode": "demo"} for t in p.tasks}
    assert assess(case, raw, snapshots=demo).execution == "simulated"
    bad = {t.id: dict(mode="live", status="failed", session_id="s", user_id="u", action="x") for t in p.tasks}
    assert assess(case, raw, snapshots=bad).end_to_end == "fail"
    assert assess(replace(case, states={}), raw).verdict == "unknown"
    assert assess(replace(case, values={("t2", "reminder_id"): "different"}), raw).verdict == "value"
    p.tasks[0].query = "删除提醒"
    assert assess(case, p.model_dump_json()).verdict == "semantic"
    p.tasks[-1].bind_slots = {}
    assert assess(case, p.model_dump_json()).structure == "binding"
    assert assess(case, "{").structure == "invalid"


def test_mixed_and_partial_exclusions_cannot_authorize_an_operation():
    for topic, endings in [
        ("receipt", ["不要保存路线和天气", "不要保存路线、天气", "不保存路线并取消天气预报",
                     "请不要保存天气为新行程", "不保存路线而是保存商家", "不要保存前者", "不要保存任何东西"]),
        ("ordinal", ["不要取消第6条和第7条", "只保留第6条", "不要删掉第6条再取消第7条", "保留第六或第七条"]),
        ("scope", ["不要保存选中的歌曲", "不要保存全部结果", "其他条目不要保存"]),
    ]:
        case = fresh(2, topic, 0)
        for phrase in endings:
            p = case.gold.model_copy(deep=True)
            p.tasks[-1].query += "，" + phrase
            assert assess(case, p.model_dump_json()).verdict != "pass", phrase


def test_no_rescue_when_excluded_object_is_the_bound_source():
    for side in (0, 1):
        for kind, names in (("receipt", ("天气", "路线")), ("two_sources", ("歌曲", "商户"))):
            case = fresh(2, kind, side)
            for name in names:
                for clause in (f"{name}不要保存", f"不要保存{name}"):
                    draft = case.gold.model_copy(deep=True)
                    draft.tasks[-1].query += "，" + clause
                    assert assess(case, _reverse(draft)).verdict == ("semantic" if name == names[side] else "pass")
