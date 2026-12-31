from copy import deepcopy
from hashlib import sha256
import json

import pytest

from evaluations.clause_policy import fit
from evaluations.clause_diagnostics import explain, swaps
from evaluations.clause_replay import IDENTITY, MARKS, PANEL, decode, development
from evaluations.clause_study import evaluate, experiment, sensitivity
from evaluations.panel_cases import fresh


def _empty(grades):
    entries = {}
    for model, rows in grades.items():
        valid = sum(mark != "X" for key, arms in rows.items() if not key.startswith("seed/") for mark in arms.values())
        entries[model] = dict(observations=1200, validated=valid, changes={})
    return dict(protocol=IDENTITY, source=sha256(PANEL.read_bytes()).hexdigest(), models=entries)


def test_public_decoder_refuses_holdouts_unaccounted_calls_and_nonsemantic_repairs():
    rows = development()
    original = _empty(rows)
    assert not any(decode(original, rows).values())
    name = next(iter(rows))
    eligible, arm, before = next((k, a, m) for k, r in rows[name].items() if k.startswith("choose/")
                                 for a, m in r.items() if m in ("P", "S"))
    for key, change in (("test/14/scope/0", "U"), ("seed/0/scope/0", "U"),
                        (eligible, "D"), (eligible, before)):
        data = deepcopy(original)
        data["models"][name]["changes"] = {key: {arm: change}}
        with pytest.raises(ValueError):
            decode(data, rows)
    data = deepcopy(original)
    data["models"][name]["changes"] = {eligible: {arm: "U"}}
    assert decode(data, rows)[name] == {(eligible, arm): "U"}
    data["models"][name]["observations"] -= 1
    with pytest.raises(ValueError):
        decode(data, rows)


def test_report_scores_pre_wave_choices_and_does_not_use_the_current_best():
    rows = next(iter(development().values()))
    order = (2, 0, 3, 1)
    _, history, _ = fit(rows, {}, order=order)
    for h in history:
        for r in h["routes"].values():
            r.update(parent="base", tentative="pair", selected="pair")
    # Distinct grades on all audit arms make a post-choice leak observable.
    for key in rows:
        if key.startswith("audit/"):
            rows[key]["pair"] = "S"
            rows[key]["base"] = "P"
    result = evaluate(rows, {}, order, {"dual": history})
    assert result["v2"] == result["scoped"]
    for view in result.values():
        assert view["dual"]["passed"] == 60 and view["dual"]["pairs"] == 30
        assert view["pair"]["gained"] == 60 and view["pair"]["pair_gain"] == 30
        assert view["pair"]["different"] == 60 and view["base"]["different"] == 0
    # An evaluator change cannot alter the chosen prompts retroactively.
    changed = {(key, "base"): "U" for key in rows if key.startswith("audit/")}
    other = evaluate(rows, changed, order, {"dual": history})
    assert other["v2"] == result["v2"]
    assert other["scoped"]["dual"]["unknown"] == 60


def test_gains_losses_and_denominators_stay_matched_over_routes():
    rows = next(iter(development().values()))
    data, traces = experiment(rows, {}, (0, 1, 2, 3))
    assert all(v["observed"] == 400 for v in data["behavior"].values())
    assert traces["dual"] == traces["v2_only"] == traces["scoped_only"]
    for view, methods in data["metrics"].items():
        counts = sensitivity([data], view)
        for m, values in methods.items():
            assert values["gained"]-values["lost"] == methods["dual"]["passed"]-values["passed"]
            assert values["pair_gain"]-values["pair_loss"] == methods["dual"]["pairs"]-values["pairs"]
            for group in ("questions", "pairs"):
                assert sum(counts[m][group][x] for x in ("wins", "ties", "losses")) == 1


def test_public_transitions_reproduce_the_entire_primary_run_with_unseen_grades_hidden():
    rows = development()
    updates = decode(json.loads(MARKS.read_text()), rows)
    frozen = json.loads(MARKS.with_name("40-clause-study.json").read_text())["models"]
    for model, d in rows.items():
        primary, _ = experiment(d, updates[model], (0, 1, 2, 3))
        assert primary == frozen[model]["primary"]
        policy, history, seen = fit(d, updates[model])
        masked = {k: {a: v if k.startswith("seed/") or (k, a) in seen else "?"
                      for a, v in row.items()} for k, row in d.items()}
        visible = {k: v for k, v in updates[model].items() if k in seen}
        assert (policy, history, seen) == fit(masked, visible)
        for v in ("v2", "scoped"):
            scores = primary["metrics"][v]
            assert scores["dual"]["different"] == scores["no_meta"]["different"] == 0
            assert scores["dual"]["passed"] < scores["joint"]["passed"]


def test_post_hoc_probes_change_one_instruction_without_rewriting_the_archived_plan():
    for topic in ("scope", "chain", "two_sources", "receipt"):
        for side in (0, 1):
            case, opposite = fresh(2, topic, side), fresh(2, topic, 1-side)
            plan = case.gold.model_copy(deep=True)
            before = plan.model_dump_json()
            assert swaps(case, opposite, plan) == {
                "renamed": "pass", "opposite_query": "semantic", "prohibit_target": "semantic",
                "exclude_other": "pass", "no_affirmative": "unknown",
            }
            assert plan.model_dump_json() == before


def test_all_explained_differences_add_up_to_the_frozen_comparison():
    rows = development()
    updates = decode(json.loads(MARKS.read_text()), rows)
    reference = json.loads(MARKS.with_name("40-clause-study.json").read_text())["models"]
    details = json.loads(MARKS.with_name("41-clause-checks.json").read_text())
    for model, data in rows.items():
        expected = sum(m == "P" for m in updates[model].values())
        checks = details["checks"][model]
        assert all(sum(v.values()) == expected for v in checks.values())
        assert checks["opposite_query"] == checks["prohibit_target"] == {"semantic": expected}
        actual = explain(data, updates[model])
        assert actual == details["differences"][model]
        for baseline, items in actual.items():
            comparison = reference[model]["primary"]["metrics"]["scoped"][baseline]
            for change in ("gained", "lost"):
                assert sum(r["count"] for r in items if r["effect"] == change) == comparison[change]
