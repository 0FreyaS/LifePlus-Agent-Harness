import pytest

from car_agent.learning.credit import Verdict as V, compare
from evaluations.evidence_credit import (EvidenceController, bank_for, certificates, classify,
                                         confirms_opposite, development, fit)
from evaluations.panel_cases import tasks
from evaluations.panel_policy import Controller, round_inputs


def test_unknown_and_execution_are_neither_wins_nor_penalties():
    for missing in (V.UNCERTAIN, V.EXECUTION):
        gap = compare({"a": V.PASS}, {"a": missing})
        assert gap.veto and gap.credit == gap.lost == 0 and gap.unresolved_success == 1
        recovered = compare({"a": missing}, {"a": V.PASS})
        assert not recovered.veto and recovered.credit == recovered.gained == 0
        assert recovered.newly_confirmed == 1 and not recovered.comparable
    certain = compare({0: V.PASS, 1: V.FAIL}, {0: V.FAIL, 1: V.PASS})
    assert certain.gained == certain.lost == 1 and certain.credit == -2 and certain.veto
    with pytest.raises(ValueError):
        compare({0: V.PASS}, {1: V.PASS})
    with pytest.raises(ValueError):
        compare({0: True}, {0: False})


def test_semantic_contradiction_must_support_the_opposite_requirement():
    for index in range(2, 14):
        group = list(tasks(index))
        for i, case in enumerate(group):
            twin = group[i ^ 1]
            assert not confirms_opposite(case, twin, case.gold)
            draft = case.gold.model_copy(deep=True)
            for left, right in zip(draft.tasks, twin.gold.tasks, strict=True):
                left.query = right.query
            assert confirms_opposite(case, twin, draft)
    assert classify("S", "corroborated") is V.UNCERTAIN
    assert classify("S", "corroborated", confirmed=True) is V.FAIL
    assert classify("X", "corroborated") is V.FAIL
    with pytest.raises(ValueError):
        classify("?", "neutral")


def test_binary_matches_original_stream_and_selective_modes_only_read_allowed_feedback():
    for model, rows in development().items():
        agent = Controller(bank_for(rows))
        for i in range(4):
            agent.update(*round_inputs(i), lambda k, a: rows[k][a])
        known = certificates()[model]
        policy, trace, accessed = fit(rows, known, "binary")
        assert len(accessed) == 400 and policy == agent.freeze()
        for before, after in zip(agent.history, trace, strict=True):
            assert before["used"] == after["used"]
            for group, item in before["routes"].items():
                for key in ("parent", "order", "selected", "tentative", "rollback", "credit"):
                    assert item[key] == after["routes"][group][key]
        new, history, used = fit(rows, known)
        masked = {k: {a: m if k.startswith("seed/") or (k,a) in used else "?" for a,m in values.items()}
                  for k,values in rows.items()}
        assert fit(masked, known) == (new, history, used)
        with pytest.raises(ValueError):
            fit({**rows, "test/14/scope/0": {}}, known)


def test_new_unresolved_success_vetoes_without_reducing_credit_or_changing_parent():
    bank = bank_for(next(iter(development().values())))
    for interruption in (V.EXECUTION, V.UNCERTAIN):
        controller = EvidenceController(bank)
        def read(k, arm):
            if k.startswith("choose/"):
                return V.PASS if arm == "check" else V.FAIL
            return V.PASS if arm == "base" else interruption
        controller.update(*round_inputs(0), read)
        for d in controller.history[0]["routes"].values():
            assert d["rollback"] and not d["audit"]["credit"] and d["audit"]["unresolved_success"]
            assert d["selected"] == "base" and d["credit"]["check"] == d["proposals"]["check"]["gained"]


def test_an_entirely_unresolved_audit_cannot_be_mistaken_for_independent_confirmation():
    agent = EvidenceController(bank_for(next(iter(development().values()))))
    def read(key, arm):
        if key.startswith("audit/"):
            return V.UNCERTAIN
        return V.PASS if arm == "check" else V.FAIL
    agent.update(*round_inputs(0), read)
    assert all(r["rollback"] and r["selected"] == "base" and not r["audit"]["comparable"]
               for r in agent.history[0]["routes"].values())


def test_new_examples_differ_from_both_prior_suites_and_challenge_binding_choice():
    from evaluations.credit_cases import confirm_set, fresh
    from evaluations.panel_policy import route
    from evaluations.slice_cases import fresh_slice

    seen = {c.request for i in range(20) for c in tasks(i)}
    seen.update(fresh_slice(topic, i, side).request for topic in ("control", "scope", "ordinal")
                for i in range(12) for side in (0, 1))
    examples = list(confirm_set())
    assert len({c.request for c in examples}) == 16
    for case in examples:
        assert case.request not in seen and route(case.request) == "save"
        _, topic, index, side = case.key.split("/")
        opposite = fresh(topic, int(index), 1 - int(side))
        assert case.grade(case.gold.model_dump_json()) == "pass"
        assert case.grade(opposite.gold.model_dump_json()) != "pass"
        p = case.gold.model_copy(deep=True)
        p.tasks[-1].query = opposite.gold.tasks[-1].query
        assert confirms_opposite(case, opposite, p)
