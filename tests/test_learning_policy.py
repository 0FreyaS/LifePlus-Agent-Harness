import json

import pytest

from car_agent.learning.features import signals
from car_agent.learning.policy import Choice, Policy


def observe(policy, session="a", picked=2, *, features=None, stale=False):
    seq = policy.archive[-1].seq + 1 if policy.archive else 1
    token = policy.trial.token if policy.trial and not stale else ""
    features = features or {"live": 2, "standard": 1}
    audit = policy.audit(features, session)
    policy.observe(Choice(seq, session, features, picked, token, policy.active.seq,
                          (policy.hint(features) or {}).get("index"), audit[0] if audit and not stale else 0,
                          policy.change_from(features) if not stale else 0))


def promote(policy, features=None):
    prefix = str(policy.active.seq)
    for session in ("fit", "fit", "check", "another-check"):
        observe(policy, prefix + session, features=features)


def test_a_session_outside_the_fit_window_is_still_not_an_independent_holdout():
    policy = Policy()
    observe(policy, "old", 1, features={"remix": 1})
    for _ in range(18):
        observe(policy, "intervening", 1, features={"remix": 1})
    observe(policy, "train")
    observe(policy, "train")
    observe(policy, "old")
    assert policy.trial and policy.trial.wins == 0
    observe(policy, "fresh")
    observe(policy, "fresh-again")
    assert policy.active.rules == ("live",)


def test_fit_does_not_count_as_validation_and_inflight_cards_cannot_promote():
    policy = Policy()
    for _ in range(4):
        observe(policy)
    assert policy.trial.support == 2 and policy.trial.wins == 0
    assert policy.hint({"live": 1}) is None
    observe(policy, "new", stale=True)
    assert policy.trial.wins == 0
    observe(policy, "other")
    observe(policy, "other")
    assert policy.trial.wins == 1 and not policy.active.rules
    observe(policy, "independent")
    assert policy.active.rules == ("live",) and policy.active.seq == 8
    assert policy.hint({"live": 3}) == {"index": 3, "version": 8, "reason": "现场版"}
    assert policy.hint({"remix": 1}) is None
    assert policy.summary()["shown"] == 0


@pytest.mark.parametrize("prior", ["stale", "irrelevant", "prompted"])
def test_exposed_sessions_cannot_become_holdouts_later_in_the_same_trial(prior):
    policy = Policy()
    observe(policy, "fit")
    observe(policy, "fit")
    if prior == "prompted":
        policy.observe(Choice(3, "exposed", {"live": 2}, 2, policy.trial.token, shown=1))
    elif prior == "irrelevant":
        observe(policy, "exposed", 1, features={"remix": 1})
    else:
        observe(policy, "exposed", stale=True)
    observe(policy, "exposed")
    assert policy.trial and policy.trial.wins == 0
    observe(policy, "independent")
    assert policy.trial.wins == 1
    observe(policy, "exposed", 3)
    assert not policy.trial and policy.history[-1]["reason"] == "counterexample"


def test_counterexample_rejects_candidate_and_hardens_future_proposals():
    policy = Policy()
    observe(policy)
    observe(policy)
    observe(policy, "probe", 3)
    assert policy.history[-1]["reason"] == "counterexample"
    assert policy.required("live") == 3 and policy.required("standard") == 2
    observe(policy)
    observe(policy)
    assert policy.trial is None
    observe(policy)
    assert policy.trial.support == 3 and policy.trial.wins == 0


def test_regression_even_in_same_session_blocks_promotion():
    policy = Policy()
    observe(policy)
    observe(policy)
    observe(policy, picked=1)
    assert policy.history[-1]["reason"] == "regression"
    for _ in range(12):
        observe(policy, "a")
    assert not policy.active.rules and policy.trial is None


@pytest.mark.parametrize("session,stale", [("fit", False), ("new", True), ("fit", True)])
def test_a_third_choice_can_disprove_a_trial_even_if_it_cannot_earn_credit(session, stale):
    policy = Policy()
    observe(policy, "fit")
    observe(policy, "fit")
    observe(policy, "probe")
    assert policy.trial.wins == 1
    observe(policy, session, 3, stale=stale)
    assert policy.trial is None and not policy.active.rules
    assert policy.history[-1]["reason"] == "counterexample" and policy.required("live") == 3


def test_silent_trial_expires_without_fresh_evidence():
    policy = Policy()
    for _ in range(14):
        observe(policy)
    assert policy.history[-1]["reason"] == "insufficient_transfer"
    assert not policy.active.rules


def test_second_revision_extends_the_first_and_manual_rollback_is_version_checked():
    policy = Policy()
    promote(policy)
    promote(policy, {"remix": 2, "standard": 1})
    assert policy.active.rules == ("live", "remix")
    assert policy.history[-1]["previous"] == 4
    assert policy.hint({"live": 3, "remix": 2})["index"] == 3
    assert policy.hint({"remix": 2})["index"] == 2
    assert not policy.rollback(9, 4)
    assert policy.rollback(9, 8)
    assert policy.active.rules == ("live",) and not policy.rollback(10, 8)


def test_unprompted_predictions_do_not_count_exposed_matches_or_let_an_old_session_settle():
    policy = Policy()
    promote(policy)
    for n in range(4):
        observe(policy, f"shown-{n}")
    assert policy.hint({"live": 2}) is None
    assert not policy.audit({"live": 2}, "shown-0")
    observe(policy, "shown-0")
    observe(policy, "hidden", stale=True)
    assert not policy.checks and policy.due == {"live": 8}
    observe(policy, "fresh", 2)
    assert not policy.due and policy.hint({"live": 3})["index"] == 3
    assert policy.summary()["audit"] == {"after": 4, "due": [], "checked": 1, "matched": 1}
    assert policy.shown == policy.matched == 4


def test_unprompted_misses_require_sequential_challenges_and_spare_unrelated_rules():
    policy = Policy()
    promote(policy)
    promote(policy, {"remix": 2})
    for n in range(4):
        observe(policy, f"shown-{n}", features={"remix": 2})
    assert policy.hint({"live": 2})
    assert policy.audit({"remix": 2}, "parallel")[0] == 12
    observe(policy, "fresh", 1, features={"remix": 2})
    policy.observe(Choice(14, "parallel", {"remix": 2}, 1, "", 8, None, 12))
    policy.observe(Choice(15, "late-visible", {"remix": 2}, 2, "", 8, 2))
    policy.observe(Choice(16, "late-visible-2", {"remix": 2}, 1, "", 8, 2))
    assert policy.checks == {13: False} and policy.due == {"remix": 13}
    observe(policy, "fresh-2", 1, features={"remix": 2})
    assert policy.checks == {13: False, 17: False}
    assert not policy.due and policy.active.rules == ("live",)
    assert policy.history[-1]["event"] == "reverted"


def test_drift_retracts_the_responsible_rule_and_dependent_descendants():
    policy = Policy()
    promote(policy)
    promote(policy, {"remix": 2})
    observe(policy, "c", 1)
    observe(policy, "c", 2, features={"remix": 2})
    assert policy.active.rules == ("live", "remix")
    observe(policy, "d", 1)
    assert policy.active.rules == () and policy.hint({"live": 2}) is None
    assert policy.shown == 3 and policy.matched == 1
    assert [row["previous"] for row in policy.history if row["event"] == "reverted"] == [8, 4]


def test_only_relevant_unambiguous_signals_are_available():
    music = [{"name": "花火 (Live)"}, {"name": "花火"}, {"name": "花火 (Remix)"}]
    assert signals("music", music, {}, "找歌", b"x") == {"live": 1, "standard": 2, "remix": 3}
    assert "live" not in signals("music", music + [{"name": "现场版"}], {}, "", b"x")
    assert not signals("music", music, {}, "不要现场版", b"x")
    assert not signals("music", music[:1], {}, "", b"x")
    assert not signals("music", music * 4, {}, "", b"x")
    assert not signals("planning", music, {}, "", b"x")
    assert not signals("music", [{"name": "live remix"}, music[0]], {}, "", b"x")
    assert not signals("music", [{}, music[0]], {}, "", b"x")


def shifted_policy(*, manual=False, protected=False):
    policy = Policy()
    if protected:
        observe(policy, "unrelated", 1, features={"standard": 1, "remix": 2})
    promote(policy)
    observe(policy, "old-winner", 1, features={"live": 1, "remix": 2})
    if manual:
        policy.rollback(len(policy.archive) + 1, policy.active.seq)
    else:
        for user in ("miss-1", "miss-2"):
            observe(policy, user, 2, features={"live": 1, "remix": 2})
    assert not policy.active.rules
    return policy


def test_change_point_needs_fresh_unprompted_contrasts_and_two_new_holdouts():
    policy = shifted_policy()
    pair = {"live": 1, "remix": 2}
    for name in ("a", "a", "old-winner", "b"):
        observe(policy, name, features=pair)
    observe(policy, "old-card", features=pair, stale=True)
    observe(policy, "missing", features={"remix": 2})
    assert policy.trial is None
    observe(policy, "c", features=pair)
    assert policy.trial.support == 3
    observe(policy, "other", features={"remix": 2})
    observe(policy, "a", features=pair)
    observe(policy, "stale", features=pair, stale=True)
    assert policy.trial.wins == 0
    observe(policy, "d", features=pair)
    observe(policy, "e", features=pair)
    assert policy.active.rules == ("remix",)
    assert policy.history[-1]["replaces"] == "现场版"


def test_excluded_sessions_do_not_supply_the_three_new_contrasts_or_settle_a_frozen_trial():
    policy = shifted_policy()
    policy.excluded_sessions.add("withdrawn")
    pair = {"live": 1, "remix": 2}
    for session in ("withdrawn", "a", "b"):
        observe(policy, session, features=pair)
    assert policy.trial is None
    observe(policy, "c", features=pair)
    assert policy.trial and policy.trial.support == 3
    policy.excluded_sessions.add("later-review")
    observe(policy, "later-review", features=pair)
    assert policy.trial.wins == 0
    observe(policy, "d", features=pair)
    observe(policy, "e", features=pair)
    assert policy.active.rules == ("remix",)
    assert "withdrawn" not in json.dumps(policy.summary())


@pytest.mark.parametrize("options", [{"manual": True}, {"protected": True}])
def test_relearning_cannot_waive_unrelated_regressions_or_follow_manual_withdrawal(options):
    policy = shifted_policy(**options)
    for i in range(8):
        observe(policy, f"new-{i}", 2, features={"live": 1, "remix": 2})
    assert not policy.trial and not policy.active.rules


def test_a_post_change_contradiction_vetoes_the_replacement():
    policy = shifted_policy()
    for i in range(3):
        observe(policy, f"new-{i}", 2, features={"live": 1, "remix": 2})
    assert policy.trial
    observe(policy, "counter", 1, features={"live": 1, "remix": 2})
    for i in range(20):
        observe(policy, f"next-{i}", 2, features={"live": 1, "remix": 2})
    assert not policy.trial and not policy.active.rules


@pytest.mark.parametrize("missing", [None, "1", True, float("nan"), float("inf"), -1])
def test_venue_features_never_guess_missing_ratings_or_break_ties(missing):
    items = [{"name": "A", "rating": missing, "distance_m": 200, "cost": 28},
             {"name": "B", "rating": 4.8, "distance_m": 200, "cost": 22}]
    assert signals("local_life", items, {"category": "cafe"}, "", b"x") == {"cafe/cost": 2}
    assert not signals("local_life", items, {"category": "cafe", "sort_by": "rating"}, "", b"x")
    assert not signals("local_life", items, {"category": "cafe"}, "距离最近", b"x")


def test_poi_recurrence_is_salted_and_never_follows_index_or_name_alone():
    items = [{"id": "111", "name": "西湖", "location": "120,30"}, {"id": "222", "name": "东湖"}]
    original = signals("navigation", items, {}, "", b"alice")
    changed = signals("navigation", items[::-1], {}, "", b"alice")
    assert set(original).isdisjoint(signals("navigation", items, {}, "", b"bob"))
    assert changed == {key: 3 - position for key, position in original.items()}
    assert not signals("navigation", [items[0], items[0]], {}, "", b"x")
    assert not signals("navigation", [items[0], {"name": "西湖"}], {}, "", b"x")
    policy = Policy()
    promote(policy, original)
    assert policy.hint(changed)["index"] == 1
    public = json.dumps(policy.summary(), ensure_ascii=False)
    assert all(text not in public for text in ["111", "西湖", "120,30", "poi/"])


def test_out_of_order_feedback_cannot_poison_the_trial():
    policy = Policy()
    observe(policy)
    with pytest.raises(ValueError):
        policy.observe(policy.archive[0])
