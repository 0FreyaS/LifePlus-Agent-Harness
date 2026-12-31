from copy import deepcopy

import pytest

from evaluations.venue_study import LENGTH, METRICS, METHODS, PREFIX, SCENARIOS, play, run, stream


def test_counterfactual_and_actual_prediction_targets_are_kept_separate():
    common = stream(15, "split", "rating", 0)
    frozen = deepcopy(common)
    for target in METRICS:
        cards = stream(15, "split", target, 0)
        assert [c.features for c in cards] == [c.features for c in common]
        assert all(len(set(c.features.values())) == 1 for c in cards[:PREFIX])
        assert all(len(set(c.features.values())) == 3 for c in cards[PREFIX:])
        assert all(c.unprompted == c.features["cafe/"+target] for c in cards)
    for method in METHODS:
        for observes in (0, 1):
            score = play(common, method, "rating", observes)
            assert score == play(common, method, "cost", observes) | {
                "target": score["target"], "wrong": score["wrong"]}
            assert common == frozen
            if observes:
                assert score["followed"] == score["correct"] + score["conflicting"]


def test_missing_cannot_distinguish_and_perfect_alignment_cannot_prove_a_unique_preference():
    for target in METRICS:
        cards = stream(41, "missing", target, 0)
        absent = [card for card in cards if "cafe/"+target not in card.features]
        assert absent and all(not c.distinguishable and c.unprompted == 1 for c in absent)
        aligned = stream(41, "aligned", target, 0)
        full = play(aligned, "both", target, 0)
        assert full["silent"] == LENGTH-PREFIX and not full["active"] and full["indistinguishable"]
        assert not full["first_split"]


def test_matched_denominators_first_choice_comparator_and_no_fake_calls():
    result = run(seeds=[2, 3, 4])
    assert not result["model_calls"] and not result["tool_calls"] and result["simulated"]
    assert len(result["groups"]) == 4 * len(SCENARIOS)
    for row in result["groups"]:
        n = result["users"]
        for method, counts in row["methods"].items():
            assert counts["silent"] + counts["correct"] + counts["conflicting"] == n * (LENGTH-PREFIX)
            assert counts["first_conflict"] <= counts["first_split"] <= n
            assert counts["target"] <= n and counts["wrong"] <= n
            assert sum(r[method][0] for r in row["by_target"].values()) == counts["correct"]
        assert all(sum(c.values()) == n for c in row["conflicts_vs"].values())
        assert row["methods"]["first"]["silent"] == n * (LENGTH-PREFIX)
        if row["scenario"] == "independent":
            assert row["methods"]["legacy"] == row["methods"]["both"]
    with pytest.raises(ValueError):
        run([0, 0])
