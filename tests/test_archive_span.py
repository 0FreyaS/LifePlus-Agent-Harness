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
