from car_agent.learning.policy import Choice, Policy, Version
from evaluations.venue_audit import run, timeline

RULE = "cafe/rating"
FULL = {RULE: 2, "cafe/cost": 1, "cafe/distance": 3}
TIE = dict.fromkeys(FULL, 2)


def due():
    agent = Policy(versions=[Version(), Version(1, (RULE,))], venue_review=True)
    for i in range(2, 6):
        agent.observe(Choice(i, str(i), FULL, 2, served_version=1, shown=2))
    assert agent.due == {RULE: 5}
    return agent


def check(p, values, choice=2, *, previous=None, sid=None):
    i = p.archive[-1].seq + 1
    p.observe(Choice(i, sid or str(i), values, choice, served_version=1,
                     audit_from=previous or p.due[RULE]))


def test_two_independent_separations_can_settle_but_two_parallel_answers_cannot():
    p = due()
    check(p, {**TIE, "cafe/cost": 3})
    assert p.summary()["audit"]["outstanding"] == [
        {"rule": "咖啡店 · 评分最高", "alternatives": ["咖啡店 · 距离最近"]}]
    check(p, {**TIE, "cafe/distance": 3}, previous=5)
    check(p, FULL, sid="6")
    assert p.due == {RULE: 6} and p.partial_checks == {6} and not p.checks
    check(p, {**TIE, "cafe/distance": 1})
    assert not p.reviewed_metrics and p.checks == {9: True}
    assert p.hint(FULL)["index"] == 2


def test_disagreement_restarts_evidence_and_ambiguous_match_cannot_erase_the_miss():
    p = due()
    check(p, {**TIE, "cafe/cost": 3})
    check(p, FULL, 3)
    assert p.misses[RULE] == 1 and not p.reviewed_metrics
    check(p, {**TIE, "cafe/distance": 1})
    assert p.reviewed_metrics == {RULE: {"cafe/distance"}}
    check(p, {RULE: 2})
    assert p.misses[RULE] == 1 and not p.hint(FULL)
    check(p, FULL, 3)
    assert not p.active.seq and not p.reviewed_metrics and not p.due
    assert p.checks == {7: False, 10: False}


def test_other_categories_and_unseen_metrics_do_not_expand_the_check():
    p = Policy(versions=[Version(1, (RULE,))], venue_review=True)
    for n in range(2, 6):
        p.observe(Choice(n, str(n), {RULE: 2, "cafe/cost": 1}, 2, served_version=1, shown=2))
    p.observe(Choice(6, "other", {"cinema/distance": 3}, 1, served_version=1))
    check(p, {RULE: 2, "cafe/cost": 3})
    assert p.checks == {7: True} and p.hint(FULL)


def test_drift_window_and_observation_counts_are_method_independent():
    cuts = set()
    for seed in range(12):
        cards, target, cut = timeline(seed, "offset", "distance", 0)
        cuts.add(cut)
        assert target == "rating"
        assert all(x.unprompted == x.features["cafe/distance" if x.seq <= cut else "cafe/rating"] for x in cards)
    assert cuts == set(range(12, 24))
    results = run([17, 21])
    assert len(results["groups"]) == 28
    for row in results["groups"]:
        for m in row["methods"].values():
            assert m["correct"] + m["conflicting"] + m["silent"] == row["cards"]
        if row["scene"] in {"independent", "aligned"} and not row["noise"]:
            assert row["methods"]["separated_checks"] == row["methods"]["joint"]
        for paired in row["review_vs"].values():
            assert all(sum(stats.values()) == results["users"] for stats in paired.values())
