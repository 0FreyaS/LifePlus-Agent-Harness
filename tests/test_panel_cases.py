from collections import Counter

import pytest

from evaluations.memory_policy import cases
from evaluations.panel_cases import TOPICS, fresh, stage, tasks


def test_v2_fixture_separation_and_semantic_contradictions():
    old = {c.request for i in range(145) for c in cases("final", i)}
    seen, counts = set(), Counter()
    seed_answers = {c.gold.model_dump_json() for i in (0, 1) for c in tasks(i)}
    for i in range(20):
        for topic in TOPICS:
            a, b = (fresh(i, topic, side) for side in range(2))
            for case, other in ((a, b), (b, a)):
                assert case.request not in seen | old and case.key.startswith(stage(i) + "/")
                seen.add(case.request)
                counts[stage(i)] += 1
                raw = case.gold.model_dump_json()
                assert case.grade(raw) == "pass"
                if i >= 2:
                    assert raw not in seed_answers
                assert case.assess(raw).end_to_end == "unknown"
                assert case.grade(other.gold.model_dump_json()) != "pass"
                swapped = case.gold.model_copy(deep=True)
                for t, u in zip(swapped.tasks, other.gold.tasks, strict=True):
                    t.query = u.query
                result = case.assess(swapped.model_dump_json())
                assert result.verdict == "semantic", (case.key, result)
    assert counts == dict(seed=40, choose=160, audit=80, test=120)
    with pytest.raises(ValueError):
        list(tasks(20))


def test_archiving_a_reminder_is_not_archiving_an_itinerary():
    case = fresh(14, "archive_source", 0)
    draft = case.gold.model_copy(deep=True)
    draft.tasks[-1].query = "把提醒列表第三项存入新行程" + case.terms["copy"][0]
    assert case.grade(draft.model_dump_json()) == "pass"
    draft.tasks[-1].query = "把行程列表第三项存入新行程"
    assert case.grade(draft.model_dump_json()) == "semantic"
    draft.tasks[-1].query = "只把第三条保存到新行程"
    assert case.grade(draft.model_dump_json()) == "unknown"
