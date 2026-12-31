import pytest

from car_agent.learning.credit import Verdict
from car_agent.learning.dual_credit import Evidence
from car_agent.learning.retrieval import State, context, step
from evaluations.clause_policy import fit
from evaluations.evidence_credit import development
from evaluations.panel_policy import ARMS, round_inputs
from evaluations.retrieval_policy import LocalController

P = Evidence(Verdict.PASS, Verdict.PASS)
F = Evidence(Verdict.FAIL, Verdict.FAIL)
U = Evidence(Verdict.UNCERTAIN, Verdict.UNCERTAIN)
D = Evidence(Verdict.PASS, Verdict.FAIL)


def transition(old, new, fresh=None, *, previous=None, coverage=True, meta=True):
    # Query 0 has one potential gain, query 1 is independent.
    seen = []
    def reveal(k, arm):
        assert (k, arm) not in seen
        seen.append((k, arm))
        if k == 1:
            assert len(seen) > 3
        parent, candidate = fresh if k == 1 and fresh else (old, new)
        return candidate if arm == "check" else parent
    result = step(previous or State("joint"), "joint", ARMS, 0, [0], [1], reveal, coverage=coverage, meta=meta)
    assert len(seen) == 5
    return result


def test_repeated_uncertainty_can_earn_coverage_but_never_correction_credit():
    after, info = transition(U, P)
    assert after.current == "check" and info["cause"] == "coverage"
    assert info["scores"]["check"] == 0
    assert transition(U, P, coverage=False)[0].current == "joint"
    assert transition(U, P, fresh=(P, P))[0].current == "joint"
    assert transition(D, P)[0].current == "joint"
    assert transition(Evidence(Verdict.EXECUTION, Verdict.EXECUTION), P)[0].current == "joint"


def test_a_credible_gain_needs_independent_support_and_can_be_reverted_without_inventing_blame():
    assert transition(F, P, fresh=(F, F))[0].current == "joint"
    after, decision = transition(F, P, fresh=(P, P))
    assert decision["cause"] == "correction" and after.current == "check"
    # One withdrawn judge is enough to stop serving, but not to assign blame.
    rollback, audit = transition(F, F, (P, D), previous=after)
    assert rollback.current == "joint" and audit["cause"] == "revert"
    assert "check" in rollback.vetoes and rollback.credit["check"] == 1
    assert transition(F, P, previous=rollback)[0].current == "joint"
    assert after.current == "check" and not after.vetoes
    severe, facts = transition(F, P, fresh=(P, F))
    assert severe.current == "joint" and facts["cause"] == "veto" and severe.credit["check"] == -2


def test_order_ablation_changes_only_nomination_priority_and_is_bounded():
    previous = State("joint", {"base": 5, "both": 3})
    assert transition(F, F, previous=previous)[1]["order"] == ["base", "both"]
    assert transition(F, F, previous=previous, meta=False)[1]["order"] == ["check", "pair"]
    with pytest.raises(ValueError):
        step(previous, "joint", ARMS, 0, [1], [1], lambda *args: P)


def test_visible_conditions_only_and_fallback_never_switches_an_unrelated_request():
    controller = LocalController(None, initial="joint")
    controller.active = False
    training, audit = round_inputs(0)
    by_id = {q.key: q.text for p in training for choice in p for q in choice}
    by_id.update({q.key: q.text for q in audit})
    one = context("先查天气，成功后搜歌")
    assert one != context("取消一项提醒") != context("查商家详情")
    def expose(q, arm):
        return P if context(by_id[q]) == one and arm == "check" else F
    controller.update(training, audit, expose)
    assert [(k, v.current) for k, v in controller.contexts.items() if v.current != "joint"] == [(one, "check")]
    prior = controller.contexts.copy()
    calls = []
    def stopped(*args):
        calls.append(args)
        if len(calls) == 95:
            raise RuntimeError("interrupted")
        return P
    with pytest.raises(RuntimeError):
        controller.update(*round_inputs(1), stopped)
    assert prior == controller.contexts and len(controller.history) == 1
    with pytest.raises(ValueError):
        controller.freeze()
    with pytest.raises(ValueError):
        controller.update(training, audit, expose)


def test_every_initialization_reveals_exactly_400_cases_and_replays_with_unread_labels_masked():
    rows = next(iter(development().values()))
    synthetic = {k: {a: v if k.startswith("seed/") else ("P" if a == "pair" else "S")
                     for a, v in r.items()} for k, r in rows.items()}
    for origin in ("base", "pair", "joint"):
        for extra in ({}, {"controller": LocalController}):
            frozen, history, seen = fit(synthetic, {}, initial=origin, **extra)
            assert all(r["parent"] == origin for r in history[0]["routes"].values())
            assert len(seen) == 400 and sum(k.startswith("audit/") for k, a in seen) == 160
            masked = {k: {a: m if k.startswith("seed/") or (k, a) in seen else "?" for a, m in row.items()}
                      for k, row in synthetic.items()}
            assert fit(masked, {}, initial=origin, **extra) == (frozen, history, seen)
    with pytest.raises(ValueError):
        fit({**synthetic, "test/15/scope/0": {}}, {}, initial="joint", controller=LocalController)
