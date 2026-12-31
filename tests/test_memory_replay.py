import json

import pytest

from evaluations.memory_replay import ARMS, encode, replay, verify


def scorecard():
    failed = "B" + "P" * 11
    passed = "P" * 12
    # The single-example candidate improves, while the paired one regresses.
    return dict(teach=[failed] * 3,
                check=[dict(current=failed, nearest=passed, pair="B" * 12),
                       dict(current=passed, nearest=passed, diverse=passed),
                       dict(current=passed, nearest=passed, diverse=passed)],
                final={arm: "PPPP" for arm in ARMS})


def test_priority_ablation_and_inspection_do_not_require_live_calls():
    card = scorecard()
    rows, trace, _ = replay(card)
    assert trace[1]["changed_set"]
    assert trace[1]["order"] == ["nearest", "diverse"]
    assert trace[1]["zero_priority_order"] == ["pair", "diverse"]
    for row in reversed(rows):
        row["untrusted"] = "not for release"
    compact = encode(list(reversed(rows)))
    assert compact == card and "not for release" not in json.dumps(compact)
    result = verify(compact, rows, "final/0/scope/0")
    assert result["history"][0]["accepted"] == "nearest"
    assert result["inspect"]["arms"]["validated"]["examples"] == ("teach/0/scope/0",)
    assert result["final"]["seen"]["complete_pairs"] == 2
    assert result["observations"] == len(rows)
    with pytest.raises(ValueError, match="differs"):
        verify(compact, rows[:-1])


def test_refuse_fake_improvements_and_nonterminal_gaps():
    card = scorecard()
    card["check"][1]["nearest"] = "X" * 12
    with pytest.raises(ValueError, match="identical"):
        replay(card)
    card = scorecard()
    card["final"]["empty"] = "PP-P"
    with pytest.raises(ValueError, match="range"):
        replay(card)
    card["final"]["empty"] = "PPP-"
    assert verify(card)["final"]["seen"]["incomplete_pairs"] == 1


def test_study_shows_first_gain_and_loss_and_excludes_incomplete_pair():
    from evaluations.memory_study import study

    marks = scorecard()
    marks["final"].update(empty="BPP-", validated="PBPP", unchecked="PBPP")
    result = study(marks)
    seen = result["groups"]["seen"]
    assert seen["pairs"] == 1 and seen["excluded"] == 2
    assert seen["changes"]["empty"] == {"gain": "final/0/scope/0", "loss": "final/0/scope/1"}
    assert set(result["examples"]) == set(seen["changes"]["empty"].values())
    assert "teach/0/scope/0" in result["teaching"]
    assert result["rounds"][0]["accepted"] == "nearest"
