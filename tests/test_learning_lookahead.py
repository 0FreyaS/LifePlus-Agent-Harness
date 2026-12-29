from copy import deepcopy
from dataclasses import replace
from random import Random

import pytest

from evaluations import learning_lookahead as search
from evaluations import learning_schedule as lab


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
