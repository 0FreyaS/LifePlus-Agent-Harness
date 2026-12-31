from car_agent.learning.archive import Lesson, Request
from car_agent.learning.archive_span import CheckedSpan, SpanOnly, intervention


def test_common_context_does_not_license_a_partial_match():
    left, right = Request("ri", "提醒整本留档"), Request("ri", "提醒头一条留档")
    assert intervention(left.text, right.text) == ("整本", "头一条")
    assert intervention("同一任务", "同一任务") == ("", "")
    bank = (Lesson(left, "r0", frozenset({1}), 1), Lesson(right, "r1", frozenset({1}), 1))
    for cls in (CheckedSpan, SpanOnly):
        policy = cls("paired", bank)
        assert policy.predict(Request("ri", "行程整本复制")).target == "i0"
        assert policy.predict(Request("ri", "行程每一条都复制")).target is None
        assert policy.predict(Request("ri", "行程只要那条")).target is None


def test_intervention_conflict_and_range_override_a_hand_choice():
    a, b = Request("ri", "提醒整本留档"), Request("ri", "提醒头一条留档")
    bank = (Lesson(a, "r0", frozenset(), 0), Lesson(b, "r1", frozenset(), 0))
    q = Request("ri", "提醒整本和第二条都要")
    assert SpanOnly("paired", bank).predict(q).target == "r2"
    assert CheckedSpan("paired", bank).predict(q).target is None
    assert CheckedSpan("paired", bank).predict(Request("ri", "从第一条到第四条的行程")).target is None


async def test_boundary_study_freezes_an_actual_rollback_and_abstention_cost(tmp_path):
    import json
    from evaluations.archive_boundary import CHALLENGE, compare_boundaries, source_states
    from car_agent.tools import LifeTools

    data = compare_boundaries(await source_states(LifeTools(str(tmp_path / "new.db")), "audit"))
    assert json.loads(json.dumps(data)) == json.loads((CHALLENGE.parent / "26-boundary-study.json").read_text())
    rolled = [(t["seed"], i) for t in data["trajectories"] for i, r in enumerate(t["rounds"], 1) if r["rolled_back"]]
    assert rolled == [(1, 3), (4, 3)]
    scores = data["scores"]
    assert scores["checked"]["wrong"] == scores["checked"]["unsafe_on_controls"] == 0
    assert scores["checked"]["passed"] < scores["fragments"]["passed"]
    assert data["versus"]["no_meta"]["lost"] == 2
    assert all(t["searches"]["checked"]["pairs"] == t["searches"]["no_meta"]["pairs"]
               for t in data["trajectories"])
