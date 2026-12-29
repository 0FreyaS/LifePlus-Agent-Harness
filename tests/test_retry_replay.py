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


def test_paired_archive_reproduces_coverage_and_overlapping_changes():
    import json
    from pathlib import Path

    from evaluations.retry_replay import MODELS, ROUNDS

    path = Path(__file__).resolve().parents[1] / "evaluations/learning/19-retry-marks.json"
    panels = json.loads(path.read_text())
    assert tuple(panels) == MODELS
    for model, clean, direct, both in zip(MODELS, [102, 138], [98, 120], [120, 173], strict=True):
        assert len(panels[model]) == ROUNDS
        report = replay(panels[model])
        assert report["phases"]["clean"]["passed"] == clean
        packed = report["injected_with_retry"]["packed"]
        assert (packed["direct"], packed["passed"], packed["incorrect"]) == (direct, both, 0)
        assert report["injected_with_retry"]["static"]["direct"] == 156
        assert report["direct_changes"]["expanded_to_packed"]["net_correct"] == 0
    transfer = report["direct_changes"]["adaptive_to_transfer"]
    assert sum(transfer["gained"].values()) == sum(transfer["lost"].values()) == 18
