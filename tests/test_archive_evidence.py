import pytest

from car_agent.learning.archive import Lesson, Request
from car_agent.learning.archive_evidence import Supported, SupportedSearch
from car_agent.learning.archive_search import Feedback


def test_local_support_transfers_across_sources_and_conflicting_alias_is_suppressed():
    a = Lesson(Request("ri", "提醒首条"), "r1", frozenset(), 1)
    b = Lesson(Request("ri", "提醒乙号"), "r2", frozenset({1}), 1)
    query = Request("ir", "行程乙号")
    assert Supported("paired", (a, b)).predict(query).target == "i2"
    assert not Supported("repeated", (a, b)).predict(query).target
    c = Lesson(Request("ir", "选中乙号存档"), "r1", frozenset(), 2)
    assert not Supported("union", (a, b, c)).predict(query).target
    assert not Supported("union", (a, b)).predict(Request("ir", "行程丙号")).target


def test_only_new_wrong_suggestions_get_additional_penalty():
    search = SupportedSearch()
    assert search.delta({1:"pass", 2:"defer", 3:"wrong"}, {1:"wrong", 2:"wrong", 3:"pass"}) == (1, 1, 1)
    with pytest.raises(ValueError):
        search.delta({1:"defer"}, {1:"unknown"})


def test_independent_review_rejects_new_risk_even_without_losing_a_pass():
    search = SupportedSearch()
    pool = [(Request("ri", f"提醒第{n}条"), Request("ri", f"行程第{n}条")) for n in [1, 2]]
    selected = search.choose(pool)
    search.teach(Feedback(q, Supported().predict(q).target, True) for p in selected for q in p)
    parent = search.current

    def check(policy):
        return {n: "pass" if n or policy.rule == "paired" else "defer" for n in range(6)}

    def audit(policy):
        return {n: "wrong" if n == 8 and policy.rule == "paired" else "defer" for n in range(6, 10)}

    search.review(check, audit)
    assert search.current is parent and search.trace[-1]["rolled_back"]
    assert search.trace[-1]["audit_new_wrong"] == 1 and search.priority["paired"] == -2


def test_new_check_audit_hold_and_controls_do_not_reuse_old_questions():
    from evaluations.archive_transfer import corpus, flatten, independent
    old, seen = corpus()
    parts, labels = independent()
    assert old["pool"] == parts.pop("pool")
    fresh = {q.text for split in parts.values() for q in flatten(split)}
    assert len(fresh) == 100 and not fresh.intersection(q.text for q in seen)
    assert all(labels[q] == "-" for q in flatten(parts["defer"]))


async def test_disjoint_study_replays_without_hidden_feedback_or_new_calls(tmp_path):
    import json
    from evaluations.archive_transfer import NEW, experiment, source_states
    from car_agent.tools import LifeTools

    results = experiment(await source_states(LifeTools(str(tmp_path / "lists.db")), "tester"))
    assert json.loads(json.dumps(results)) == json.loads((NEW.parent / "24-scope-transfer.json").read_text())
    for k, totals in results["scores"].items():
        assert totals["wrong"] + totals["passed"] + totals["abstained"] == 32 * 48
        assert totals["utility"] == totals["passed"] - 3 * totals["wrong"]
        if k != "supported":
            d = results["versus"][k]
            assert d["gained"] - d["lost"] == results["scores"]["supported"]["passed"] - totals["passed"]
    assert results["scores"]["supported"] == results["scores"]["no_meta"]
    assert results["scores"]["supported"]["unsafe_on_controls"] == 0
