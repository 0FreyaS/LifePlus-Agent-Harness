from copy import deepcopy

import pytest

from car_agent.tools import LifeTools
from evaluations.archive_study import corpus, correct, flatten, learn, source_states


async def test_learning_has_no_access_to_holdout_answers_or_validation_memory(tmp_path):
    parts, labels = corpus()
    states = await source_states(LifeTools(str(tmp_path / "test.db")), "one")
    held = set(flatten(parts.pop("hold")))
    pool = set(flatten(parts["pool"]))
    assert len(held) == 48 and len(pool) == 48
    training = {q: answer for q, answer in labels.items() if q not in held}
    engine, chosen = learn(parts, training, states, 0)
    assert len({i for v in chosen for i in v}) == 8
    assert engine.spent.isdisjoint(held)
    assert all(r.request in pool for r in engine.lessons)
    with pytest.raises(ValueError):
        engine.choose(parts["pool"])
    query, expected = next(iter(training.items()))
    assert correct(query, expected, expected, states)
    assert not correct(query, "i2", expected, states)
    expired = deepcopy(states)
    expired["r"]["tool_result"]["ok"] = False
    with pytest.raises(ValueError):
        correct(query, expected, expected, expired)


async def test_frozen_experiment_is_reproducible_and_counts_regressions(tmp_path):
    import json
    from evaluations.archive_study import DATA, experiment

    states = await source_states(LifeTools(str(tmp_path / "new.db")), "independent")
    observed = experiment(states)
    assert json.loads(json.dumps(observed)) == json.loads(
        (DATA.parent / "22-archive-order-study.json").read_text())
    for name, stat in observed["scores"].items():
        assert sum(v for k, v in stat.items() if k != "both_passed") == 32 * 48
        if name != "full":
            delta = observed["versus"][name]
            assert delta["gained"] - delta["lost"] == observed["scores"]["full"]["passed"] - stat["passed"]
    assert observed["versus"]["no_meta"]["lost"] > observed["versus"]["no_meta"]["gained"]
