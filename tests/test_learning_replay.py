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


def test_curriculum_order_sensitivity_is_reproducible_and_outputs_are_append_only(tmp_path):
    report = run(4)
    counts = report["order_sensitivity"]
    assert sum(counts[k] for k in ("wins", "losses", "ties")) == 4
    output = tmp_path / "results.json"
    main(["--orders", "4", "--output", str(output)])
    assert json.loads(output.read_text()) == report
    with pytest.raises(FileExistsError):
        main(["--orders", "4", "--output", str(output)])
    with pytest.raises(ValueError):
        run(0)
