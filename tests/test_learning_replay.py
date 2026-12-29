import json
from copy import deepcopy

import pytest

from car_agent.learning.replay import curriculum, experiment, fit, held_out, score
from evaluations.learning_replay import main, run


def test_the_frozen_test_split_cannot_modify_the_learner_or_appear_in_training():
    train, tests = curriculum(), held_out()
    assert not set(x.case for x in train) & set(x.case for x in tests)
    agent, _ = fit(train)
    frozen = deepcopy(agent)
    measured, results = score(agent, tests)
    assert frozen == agent and len(results) == len(tests)
    assert sum(measured.values()) == len(tests)
    assert measured["incorrect"] == measured["changed_valid"] == measured["unsafe"] == 0
    assert measured["repaired"] > 0 and measured["abstained"] > 0


def test_matched_controls_use_identical_cases_and_tagged_synthetic_evidence():
    result = experiment()
    assert result["model_calls"] == result["tool_calls"] == 0
    assert result["scope"] == "synthetic_binding_replay"
    assert "grammar_only" in result["methods"] and result["methods"]["no_learning"]["repaired"] == 0
    for method, cases in result["outcomes"].items():
        assert set(cases) == set(result["outcomes"]["no_learning"])
        row = result["methods"][method]
        assert row["repaired"] + row["abstained"] + row["incorrect"] == result["repairable"]
        assert row["blocked"] + row["unsafe"] == result["controls"]
        assert row["untouched"] + row["changed_valid"] == result["valid"]


def test_valid_json_is_insufficient_when_the_request_calls_for_just_the_selected_item():
    challenge = experiment()["scope_challenge"]
    assert challenge["skills"][0]["source"] == "weather"
    assert challenge["timeline"][2]["edit"] == "defer"
    assert challenge["methods"]["grammar_only"]["unsafe"] == challenge["requires_retry"]
    assert challenge["methods"]["adaptive_search"]["unsafe"] == 0
    assert challenge["methods"]["adaptive_search"]["repaired"] == 3
    assert challenge["methods"]["adaptive_search"]["blocked"] == 6
    assert challenge["methods"]["request_check"]["blocked"] == 6
    assert challenge["methods"]["combined"]["blocked"] == 6


def test_the_counterfactual_flips_only_one_example_and_replays_the_same_evaluation():
    with_evidence = experiment()
    alternative = experiment(counterexample=False)
    assert with_evidence["timeline"][:2] == alternative["timeline"][:2]
    assert all(a["edit"] == b["edit"] for a, b in zip(with_evidence["timeline"], alternative["timeline"]))
    assert [a["case"] for a, b in zip(with_evidence["timeline"], alternative["timeline"])
            if a["included"] != b["included"]] == ["r03"]
    assert with_evidence["admitted"] == alternative["admitted"] + 1 == 23
    assert alternative["timeline"][2]["changes"] == []
    assert with_evidence["timeline"][6]["guard"] == "cue"
    assert alternative["timeline"][6]["guard"] == "shape"
    assert with_evidence["outcomes"]["grammar_only"] == alternative["outcomes"]["grammar_only"]
    assert with_evidence["fixture_sha256"] == alternative["fixture_sha256"]


def test_curriculum_order_sensitivity_is_reproducible_and_outputs_are_append_only(tmp_path):
    report = run(4)
    counts = report["order_sensitivity"]
    changes = report["without_feedback"]["changed_outcomes"]
    assert not changes["no_learning"] and not changes["grammar_only"]
    assert len(changes["adaptive_search"]) == 2
    assert all(row == {"without": "abstained", "with": "repaired"} for row in changes["adaptive_search"].values())
    assert sum(counts[k] for k in ("wins", "losses", "ties")) == 4
    output = tmp_path / "results.json"
    main(["--orders", "4", "--output", str(output)])
    assert json.loads(output.read_text()) == report
    with pytest.raises(FileExistsError):
        main(["--orders", "4", "--output", str(output)])
    with pytest.raises(ValueError):
        run(0)
