from itertools import permutations

import pytest

from car_agent.learning.policy import Choice, MAX_TRIAL_CARDS, Policy

METRICS = ("cost", "distance", "rating")
ALIGNED = {f"cafe/{key}": 2 for key in METRICS}


def offer(policy, values, *, chosen=2, session=None, stale=False, shown=None):
    i = len(policy.archive) + 1
    policy.observe(Choice(i, session or str(i), values, chosen, "" if stale or not policy.trial else policy.trial.token,
                          policy.active.seq, shown))


@pytest.mark.parametrize("order", list(permutations(METRICS)))
def test_no_lexical_winner_and_both_phases_need_contrasts(order):
    old, current = Policy(venue_check="legacy"), Policy()
    same = {"cafe/" + key: 2 for key in order}
    split = dict(zip(same, (1, 2, 3), strict=True))
    for p in (old, current):
        for _ in range(4):
            offer(p, same)
    assert old.active.rules == ("cafe/cost",)
    assert not current.active.rules and current.trial is None and current.hint(split) is None
    assert len(current.summary()["indistinguishable"]) == 3
    offer(current, split)
    assert not current.indistinguishable and current.trial.rule == "cafe/" + order[1]
    for _ in range(2):
        offer(current, same)
    assert len(current.summary()["trial"]["needs_contrast"]) == 2
    assert not current.active.seq and current.trial.wins == 2
    offer(current, split)
    assert current.active.rules == ("cafe/" + order[1],)
    assert current.hint(split)["index"] == 2
    assert "indistinguishable" not in current.summary()


def test_distinct_witnesses_can_separate_competitors_individually_but_missing_fields_cannot():
    p = Policy()
    vs_cost = {**ALIGNED, "cafe/cost": 3}
    vs_distance = {**ALIGNED, "cafe/distance": 1}
    for values in (ALIGNED, ALIGNED, vs_cost, {"cafe/rating": 2}):
        offer(p, values)
    assert not p.trial
    offer(p, vs_distance)
    assert p.trial.rule == "cafe/rating"
    offer(p, vs_cost)
    offer(p, {"cafe/rating": 2})
    assert p.summary()["trial"]["needs_contrast"] == ["咖啡店 · 距离最近"]
    offer(p, vs_distance)
    assert p.active.rules == ("cafe/rating",)


def test_late_confound_and_insufficient_transfer_are_not_negative_evidence():
    p = Policy()
    split = {"cafe/rating": 2, "cafe/cost": 1, "cafe/distance": 3}
    offer(p, split)
    offer(p, split)
    assert p.trial and not p.trial.contrasts.unresolved
    for _ in range(MAX_TRIAL_CARDS):
        offer(p, ALIGNED)
    assert p.trial is None and not p.active.rules
    assert p.history[-1]["reason"] == "indistinguishable" and not p.penalties
    assert p.required("cafe/rating") == 2


@pytest.mark.parametrize("context", [{"session": "1"}, {"stale": True}, {"shown": 2}, {"session": "excluded"}])
def test_ineligible_contrasts_cannot_release_a_frozen_venue_trial(context):
    p = Policy()
    p.excluded_sessions.add("excluded")
    split = {**ALIGNED, "cafe/cost": 1, "cafe/distance": 3}
    for values in (ALIGNED, ALIGNED, split, ALIGNED, ALIGNED):
        offer(p, values)
    offer(p, split, **context)
    assert not p.active.seq and len(p.trial.contrasts.unresolved) == 2
    offer(p, split)
    assert p.active.seq == 7


def test_a_disagreement_can_still_veto_during_waiting_and_conditions_do_not_cross_categories():
    p = Policy()
    split = {**ALIGNED, "cafe/cost": 1, "cafe/distance": 3}
    for values in (ALIGNED, ALIGNED, split, ALIGNED, ALIGNED):
        offer(p, values)
    offer(p, {k.replace("cafe", "cinema"): v for k, v in split.items()})
    assert p.trial and len(p.trial.contrasts.unresolved) == 2
    offer(p, split, chosen=3)
    assert not p.active.seq and not p.trial
    assert p.history[-1]["reason"] == "counterexample" and p.required("cafe/rating") == 3


def test_old_ticket_cannot_promote_a_newly_contested_hypothesis():
    p, previous = Policy(), Policy(venue_check="legacy")
    split = {**ALIGNED, "cafe/rating": 1, "cafe/distance": 3}
    for state in (p, previous):
        offer(state, ALIGNED)
        offer(state, split)
    assert p.trial.rule == previous.trial.rule == "cafe/cost"
    assert p.trial.token != previous.trial.token
    for seq in (3, 4):
        p.observe(Choice(seq, str(seq), split, 2, previous.trial.token))
    assert not p.active.seq and not p.trial.wins and p.trial.contrasts.unresolved
    with pytest.raises(ValueError):
        Policy(venue_check="unknown")
