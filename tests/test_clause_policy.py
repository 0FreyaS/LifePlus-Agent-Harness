from itertools import product

import pytest

from car_agent.learning.credit import Verdict as V
from car_agent.learning.dual_credit import Evidence, nominate, review
from evaluations.clause_policy import DualController, fit
from evaluations.evidence_credit import bank_for, development, fit as legacy
from evaluations.panel_policy import round_inputs, route


def test_all_pairings_give_credit_by_intersection_and_protect_either_witness():
    for a, b, c, d in product(V, repeat=4):
        result = review({"q": Evidence(a, b)}, {"q": Evidence(c, d)})
        gain = a == b == V.FAIL and c == d == V.PASS
        loss = a == b == V.PASS and c == d == V.FAIL
        assert result.credit == int(gain) - 3*int(loss)
        assert result.veto == (a == V.PASS and c != V.PASS or b == V.PASS and d != V.PASS)
        assert result.comparable == (a == b and c == d and {a, c} <= {V.PASS, V.FAIL})
    with pytest.raises(ValueError):
        Evidence(V.FAIL, "unknown")
    with pytest.raises(ValueError):
        review({}, {})
    with pytest.raises(ValueError):
        review({"a": Evidence(V.PASS, V.PASS)}, {"b": Evidence(V.PASS, V.PASS)})


def test_matching_totals_on_different_questions_are_not_agreement():
    bad = Evidence(V.FAIL, V.FAIL)
    left, right = Evidence(V.PASS, V.FAIL), Evidence(V.FAIL, V.PASS)
    result = review({"q": bad, "r": bad}, {"q": left, "r": right})
    assert result.disputed == 2 and not result.credit and not result.comparable
    # A witness cannot be replaced by a different witness with an identical pass count.
    swap = review({"a": left}, {"a": right})
    assert swap.veto and not swap.credit


def test_prior_single_witness_can_block_a_gain_but_cannot_create_a_penalty_or_guess_missing_arm():
    bad, good = Evidence(V.FAIL, V.FAIL), Evidence(V.PASS, V.PASS)
    mixed = Evidence(V.FAIL, V.PASS)
    panel = {"a": {"q": bad}, "b": {"q": good}, "c": {"q": good}}
    protected = [{"a": mixed, "b": bad}, {"b": good, "c": bad}]
    best, eligible, trials = nominate("a", ["b", "c"], panel, protected)
    assert eligible and best == "c"
    assert trials["b"]["forgotten"] == 1 and trials["c"]["forgotten"] == 0
    assert trials["b"]["credit"] == trials["c"]["credit"] == 1


def test_no_audit_comparability_rolls_back_and_incomplete_wave_updates_nothing():
    rows = next(iter(development().values()))
    agent = DualController(bank_for(rows))

    def read(key, arm):
        if key.startswith("audit/"):
            return Evidence(V.FAIL, V.PASS)
        value = V.PASS if arm == "check" else V.FAIL
        return Evidence(value, value)

    agent.update(*round_inputs(0), read)
    for item in agent.history[0]["routes"].values():
        assert item["rollback"] and item["selected"] == "base"
        assert not item["audit"]["comparable"] and not item["audit"]["credit"]
        assert item["disputes"] > 0
    before = repr(vars(agent))
    calls = []

    def broken(key, arm):
        calls.append(key)
        if len(calls) == 95:
            raise RuntimeError("Interrupted")
        return read(key, arm)

    with pytest.raises(RuntimeError):
        agent.update(*round_inputs(1), broken)
    assert repr(vars(agent)) == before


def test_dispute_revisits_only_use_previous_observations_in_the_same_route():
    rows = next(iter(development().values()))
    agent = DualController(bank_for(rows))
    options, _ = round_inputs(0)
    original = agent.choose(options)
    left, right = options[0]
    other = left if original[:2] == right else right
    group = route(other[0].text)
    unrelated = next(g for g in agent.disputes if g != group)
    agent.disputes[unrelated].update(t.text for t in other)
    assert agent.choose(options)[:2] == original[:2]
    agent.disputes[group].update(t.text for t in other)
    assert agent.choose(options)[:2] == other
    agent.revisit = False
    assert agent.choose(options) == original


def test_no_disputes_matches_the_original_neutral_controller_decision_for_decision():
    for rows in development().values():
        for meta in (True, False):
            policy, trace, accessed = fit(rows, {}, meta=meta)
            previous, history, known = legacy(rows, set(), "neutral", meta=meta)
            assert policy == previous and accessed == known and len(accessed) == 400
            for before, after in zip(history, trace, strict=True):
                assert before["used"] == after["used"]
                for group, item in before["routes"].items():
                    for field in ("parent", "order", "selected", "tentative", "rollback", "credit"):
                        assert item[field] == after["routes"][group][field]


def test_erasing_every_unseen_label_cannot_change_selections_or_witnesses():
    for rows in development().values():
        changes = {(key, arm): "S" if mark == "P" else "P"
                   for key, grades in rows.items() if key.startswith("choose/")
                   for arm, mark in grades.items() if arm in ("pair", "check")}
        result = fit(rows, changes)
        seen = result[-1]
        masked = {k: {a: v if k.startswith("seed/") or (k, a) in seen else "?"
                      for a, v in row.items()} for k, row in rows.items()}
        assert len(seen) == 400 and sum(k.startswith("choose/") for k, a in seen) == 240
        assert result == fit(masked, {k: v for k, v in changes.items() if k in seen})
        with pytest.raises(ValueError):
            fit(rows, {("test/14/ordinal/0", "base"): "P"})
        with pytest.raises(ValueError):
            fit(rows, {}, order=(0, 3, 1, 1))
