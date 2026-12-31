from itertools import product

from car_agent.learning.policy import Choice, Policy
from car_agent.learning.venue_evidence import with_consensus
from evaluations.venue_consensus import JOINT, rollout, run, schedule, score
from evaluations.venue_study import PREFIX, play

SAME = {"cafe/cost": 2, "cafe/rating": 2, "cafe/distance": 2}


def test_joint_evidence_is_confined_to_one_complete_same_category_list():
    assert with_consensus(SAME) == {**SAME, JOINT: 2}
    assert JOINT not in SAME
    for values in ({**SAME, "cafe/distance": 1}, {"cafe/cost": 2, "cafe/rating": 2},
                   {**SAME, "cafe/cost": False}, dict.fromkeys(SAME, True), dict.fromkeys(SAME, 0),
                   {"cafe/cost": 2, "cafe/rating": 2, "cinema/distance": 2}):
        assert with_consensus(values) == values


def test_new_proposal_is_guarded_and_its_retirement_cannot_open_a_change_point_for_one_metric():
    p = Policy()
    common = with_consensus(SAME)
    for seq in range(1, 5):
        assert not p.hint(common)
        p.observe(Choice(seq, str(seq), common, 2, p.trial.token if p.trial else ""))
    assert p.active.rules == (JOINT,)
    assert p.hint(common)["index"] == 2
    assert "且" in p.hint(common)["reason"]
    assert not p.hint(with_consensus({**SAME, "cafe/rating": 1}))
    for seq in (5, 6):
        p.observe(Choice(seq, str(seq), common, 3, served_version=p.active.seq, shown=2))
    assert not p.active.rules and not p.changes


def test_separate_procedures_match_the_previously_frozen_methods():
    for scene, method, following in product(("split", "aligned", "independent", "missing"), ("legacy", "separate"), (0, 1)):
        cards, target = schedule(16, scene, "distance", .1)
        values = score(cards, rollout(cards, method, following), target, PREFIX)
        before = play(cards, "legacy" if method == "legacy" else "both", target, following)
        assert all(values[k] == before[k] for k in
                   ("correct", "conflicting", "silent", "target", "first_split", "first_conflict", "predicted"))


def test_matching_across_drift_and_complete_unconfounded_control():
    result = run([1, 2, 3])
    assert len(result["groups"]) == 24 and result["users"] == 9
    for row in result["groups"]:
        for stats in row["methods"].values():
            assert stats["correct"] + stats["conflicting"] + stats["silent"] == row["cards"] == 9*28
        if row["scene"] == "independent":
            assert row["methods"]["separate"] == row["methods"]["joint"]
        if row["scene"] == "shift":
            assert row["after_shift"]["cards"] == 9*18
    cards, target = schedule(22, "shift", "cost", 0)
    assert target == "distance"
    assert all(c.unprompted == c.features["cafe/cost" if c.seq <= 18 else "cafe/distance"] for c in cards)
