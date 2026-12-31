import pytest

from evaluations.evidence_credit import development
from evaluations.retrieval_study import distribution, measure, relative


def test_paired_report_does_not_count_an_unknown_as_a_confirmed_error():
    a = relative("PPPSPS", "PSUPPP")
    assert a["gained"] == 2 and a["lost"] == 2
    assert a["confirmed_gain"] == 1 and a["confirmed_loss"] == 2
    assert a["pair_gain"] == 1 and a["pair_loss"] == 1
    assert distribution([a, a])["questions"]["ties"] == 2
    with pytest.raises(ValueError):
        relative("P", "S")


def test_a_next_round_intervention_does_not_report_a_gain_before_the_switch():
    source = next(iter(development().values()))
    synthetic = {k: {arm: mark if k.startswith("seed/") else "P" if arm == "check" else "B"
                     for arm, mark in row.items()} for k, row in source.items()}
    # No evidence for switching until the very last wave starts. Final choice
    # can change but the independent pre-wave observations cannot.
    for key in synthetic:
        if not key.startswith("seed/") and int(key.split("/")[1]) < 11:
            synthetic[key]["check"] = "B"
    out = measure(synthetic, {}, (0, 1, 2, 3))
    for method, behavior in out["behavior"].items():
        assert behavior["different"] == 0 and behavior["observed"] == 400
        assert out["metrics"]["scoped"]["policies"][method]["passed"] == 0
    assert out["metrics"]["v2"]["fixed"]["check"]["passed"] == 20
    assert any(b["switched"] for b in out["behavior"].values())
