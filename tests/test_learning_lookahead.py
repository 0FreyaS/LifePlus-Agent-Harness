from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from random import Random

import pytest

from evaluations import learning_lookahead as search
from evaluations import learning_schedule as lab


def test_recovery_scorecard_only_exports_frozen_aggregates():
    root = Path(__file__).resolve().parents[1]
    report = json.loads((root / "evaluations/learning/17-feedback-replanning.json").read_text())
    public = json.loads((root / "frontend/src/feedbackStudy.json").read_text())
    assert search.snapshot(report) == public
    assert public["orders"] == 64 and public["slots"] == 16
    assert public["repairable"] == 39 and public["controls"] == 21
    assert "history" not in str(public) and "first_order" not in str(public)
    with pytest.raises(ValueError):
        search.snapshot({"scope": "synthetic_practice_lookahead"})
    with pytest.raises(SystemExit):
        search.main(["--snapshot", "without-recovery.json"])


def test_search_reads_development_faults_but_not_the_answer_or_simulated_evidence():
    engine, _ = lab.fit(lab.curriculum(104))
    before = deepcopy(engine)
    dev = lab.evaluation(1000)
    stripped = [replace(s, probe=replace(s.probe, expected=None, evidence=None)) for s in dev]
    path, simulated = search.plan(engine, stripped, set(), 16, width=8)
    assert path and len(set(path)) == len(path) and simulated > 0
    assert (path, simulated) == search.plan(engine, dev, set(), 16, width=8)
    assert engine == before
    for budget, width in [(0, 1), (17, 8), (4, 1000)]:
        with pytest.raises(ValueError):
            search.plan(engine, dev, set(), budget, width=width)


def test_a_planner_copy_cannot_publish_rules_even_when_real_feedback_is_missing(monkeypatch):
    engine, _ = lab.fit(lab.curriculum(104))
    dev = lab.evaluation(1000)
    gates = [lab.evaluation(2000)]
    frozen = deepcopy(engine)

    def fake(projected, examples, tried, budget):
        assert budget == 4
        projected.programs.clear()
        projected.credit["shape"] = 99
        projected.archive.clear()
        return [("anchor", "name")], 30

    def forbidden(*_):
        pytest.fail("Missing feedback must not consult the teacher")

    monkeypatch.setattr(lab, "make", forbidden)
    after, history = lab.practice(engine, dev, gates, 3000, Random(1), "reassign",
                                  planner=fake, missing=frozenset({1, 2, 3, 4}))
    assert after == engine == frozen
    assert history[0]["withheld"] == 4 and not history[0]["accepted"]
    assert history[0]["simulated"] == 30


def test_dev_order_103_exposes_a_transfer_gain_and_a_cost_under_missing_feedback():
    complete = search.evaluate(103, interrupted=False)
    gaps = search.evaluate(103, interrupted=True)
    assert complete["scores"]["beam"]["correct"] == 30
    assert complete["scores"]["reactive"]["correct"] == 27
    assert complete["beam_against"]["reactive"] == {"gained": 12, "lost": 9, "delta": 3}
    assert gaps["scores"]["beam"]["correct"] < gaps["scores"]["reactive"]["correct"]
    for report in (complete, gaps):
        for name, row in report["scores"].items():
            assert row["protected"] == 21 and row["errors"] == 0
            assert 0 <= row["labels"] <= row["requests"] <= 16
            if name != "grammar_with_scope":
                assert row["requests"] - row["labels"] == (2 if report is gaps else 0)


def test_all_proposals_are_frozen_before_final_examples_and_reports_have_no_payloads(monkeypatch):
    original, evaluation = search.practice, search.evaluation
    steps = []

    def watch(*args, **kwargs):
        steps.append("search")
        return original(*args, **kwargs)

    def samples(start, *, final=False):
        if final:
            assert steps == ["search"] * 3
            steps.clear()
        return evaluation(start, final=final)

    monkeypatch.setattr(search, "practice", watch)
    monkeypatch.setattr(search, "evaluation", samples)
    report = search.experiment(64, 1)
    assert report["model_calls"] == report["tool_calls"] == 0
    assert report["interrupted_slots"] == [5, 13]
    assert "invalid_plan" not in str(report) and "projection-" not in str(report)
    assert not steps
    with pytest.raises(ValueError):
        search.experiment(0, 129)



def test_replanning_reacts_only_after_a_gap_and_does_not_grant_extra_lessons():
    report = search.experiment(103, 1, recovery=True)
    complete = report["complete"]["first_order"]
    assert complete["history"]["adaptive"] == complete["history"]["beam"]
    gaps = report["interrupted"]["first_order"]
    adaptive, beam = (gaps["history"][m] for m in ("adaptive", "beam"))
    assert adaptive[0] == beam[0]
    assert adaptive[1]["topics"][0] == beam[1]["topics"][0]
    assert adaptive[1]["topics"][1:] == [("anchor", "name")] * 3
    assert adaptive[1]["accepted"] and not beam[1]["accepted"]
    assert gaps["adaptive_against"]["beam"] == {"gained": 9, "lost": 6, "delta": 3}
    assert gaps["scores"]["adaptive"]["labels"] == gaps["scores"]["beam"]["labels"] == 14
    assert gaps["scores"]["adaptive"]["requests"] == 16
    assert report["random_slots_by_seed"] == [sorted(Random(10103).sample(range(1, 17), 2))]
    assert report["random"]["first_order"]["missing"] == report["random_slots_by_seed"][0]


def test_gap_replanning_keeps_earlier_evidence_and_cannot_see_future_gaps(monkeypatch):
    original, observed = lab.prioritize, []
    initial, _ = lab.fit(lab.curriculum(104))

    def observe(candidate, *args, **kwargs):
        observed.append([e.session for e in candidate.archive if e.session.isdigit()])
        return original(candidate, *args, **kwargs)

    monkeypatch.setattr(lab, "prioritize", observe)
    for gaps in ({2}, {2, 4}):
        observed.clear()
        _, history = lab.practice(
            initial, lab.evaluation(1000), [lab.evaluation(2000)], 3000, Random(1), "reassign",
            planner=lambda *_: ([("route", "content")], 1), missing=frozenset(gaps), recover_on_gap=True)
        assert observed and observed[0] == ["3000"]
        assert all("3001" not in prior for prior in observed)
        if len(gaps) == 1:
            prefix = history[0]["topics"][:3]
        else:
            assert history[0]["topics"][:3] == prefix
    with pytest.raises(ValueError):
        lab.practice(initial, [], [], 1000, Random(0), "reassign", recover_on_gap=True)


def test_replanning_cannot_keep_a_batch_without_real_feedback(monkeypatch):
    initial, _ = lab.fit(lab.curriculum(104))
    monkeypatch.setattr(lab, "teach", lambda *_: pytest.fail("invented a lesson"))
    candidate, history = lab.practice(
        initial, lab.evaluation(1000), [lab.evaluation(2000)], 3000, Random(1), "reassign",
        planner=lambda *_: ([("route", "content")], 1), missing=frozenset(range(1, 5)), recover_on_gap=True)
    assert initial == candidate and history[0]["withheld"] == 4
    assert history[0]["scans"] == 3 and not history[0]["accepted"]



def test_deferred_feedback_obeys_the_shared_budget_and_requires_both_gates():
    experiment = search.experiment(128, 1, deferral=True)
    complete = experiment["complete"]["totals"]
    for name in ("reactive", "adaptive"):
        assert complete[name] == complete["staged_" + name]
    report = experiment["two_missing"]["first_order"]
    assert report["missing"] == [6, 7]
    assert set(report["comparisons"]) == {"staged_reactive_vs_reactive", "staged_adaptive_vs_adaptive",
                                          "staged_adaptive_vs_staged_reactive"}
    for name in ("reactive", "adaptive"):
        staged, base = report["scores"]["staged_" + name], report["scores"][name]
        assert staged["correct"] == 27 and base["correct"] == 24
        assert base["labels"] == 14 and base["requests"] == 16
        assert staged["labels"] == (14 if name == "reactive" else 13)
        assert staged["requests"] == staged["labels"] + 2
        assert staged["staged"] == staged["rechecked"] == staged["promoted_after_recheck"] == 1
        _, pending, accepted, _ = report["history"]["staged_" + name]
        assert not pending["accepted"] and pending["staged"]
        assert accepted["accepted"] and accepted["recheck"] == {"lost": 0, "errors": 0}
    with pytest.raises(ValueError):
        search.experiment(1, 1, recovery=True, deferral=True)
