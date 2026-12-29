import pytest

from evaluations.retry_replay import replay


def test_observed_retry_is_only_used_on_abstention():
    marks = dict(fit="P"*39, test="F"*15, clean="X" + "P"*14)
    result = replay([marks])
    assert result["phases"]["clean"]["invalid"] == 1
    assert sum(group["passed"] for group in result["clean_by_family"].values()) == 14
    packed = result["injected_with_retry"]["packed"]
    assert packed["gained"] == packed["passed"] == 10
    assert packed["fallback"] == 5
    marks.update(test="P"*15)
    for stat in replay([marks])["injected_with_retry"].values():
        assert stat["direct"] + stat["fallback"] == 15
        assert stat["lost"] == stat["incorrect"]
        assert stat["passed"] == 15 - stat["lost"]


def test_held_out_success_cannot_create_training_labels_or_cross_rounds():
    a = dict(fit="P"*39, test="P"*15, clean="P"*15)
    b = {**a, "fit": "F"*39}
    assert replay([b])["injected_with_retry"]["packed"]["direct"] == 0
    assert replay([a, b])["injected_with_retry"]["packed"]["direct"] == 10
    with pytest.raises(ValueError):
        replay([{**a, "clean": "X"*14}])
    with pytest.raises(ValueError):
        replay([{**a, "fit": "?"*39}])
