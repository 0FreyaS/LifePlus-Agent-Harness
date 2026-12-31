import json

from evaluations.memory_diagnostics import ARCHIVE, MODELS, diagnose


def test_frozen_scores_include_losses_missing_usage_and_shared_prompts():
    archive = json.loads(ARCHIVE.read_text())
    for model, expected, unknown in zip(MODELS, [(1155, 828, 1077, 1150), (1154, 1031, 1154, 1154)], (0, 1), strict=True):
        review = diagnose(archive[model])
        assert review["unknown"] == unknown
        assert sum(row["teaching_failures"] for row in review["order"]) == 1
        panels = [review["final"][k] for k in ("seen", "held_out")]
        assert sum(p["complete_pairs"] for p in panels) == expected[0]
        for p in panels:
            assert p["arms"]["unchecked"]["same_prompt"] == p["items"]
        for arm, total in zip(("empty", "validated", "all"), expected[1:], strict=True):
            assert sum(p["arms"][arm]["both_passed"] for p in panels) == total
        if model == MODELS[0]:
            assert sum(c["all_only"] for c in review["gaps"].values()) == 79
            assert sum(c["validated_only"] for c in review["gaps"].values()) == 7
            assert review["gaps"]["chain"]["validated_binding"] == 36


def test_learning_center_is_rebuilt_from_classifications_only():
    from evaluations.memory_study import study

    cards = json.loads(ARCHIVE.read_text())
    screen = ARCHIVE.parents[2] / "frontend/src/memoryStudy.json"
    archive = json.loads(screen.read_text())
    assert tuple(archive) == MODELS
    for model, data in archive.items():
        assert data == json.loads(json.dumps(study(cards[model])))
