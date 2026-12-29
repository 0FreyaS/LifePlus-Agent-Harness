import pytest

from evaluations.memory_cases import FAMILIES, contrast
from evaluations.memory_run import BLOCKS


def test_splits_and_minimal_contrasts():
    seen = set()
    for split in ("teach", "check", "final"):
        for index in range(BLOCKS if split == "final" else 3):
            for family in FAMILIES if split == "final" else FAMILIES[:6]:
                left, right = contrast(split, index, family)
                for case, other in ((left, right), (right, left)):
                    assert case.request not in seen
                    seen.add(case.request)
                    assert case.grade(case.gold.model_dump_json(exclude_defaults=True)) == "pass"
                    assert case.grade(other.gold.model_dump_json()) != "pass"
    with pytest.raises(ValueError):
        contrast("teach", 0, "chain")


def test_independent_permutation_and_actual_evidence():
    case, _ = contrast("final", 2, "source")
    plan = case.gold.model_copy(deep=True)
    first, second, last = plan.tasks
    plan.tasks = [second, first, last]
    first.id = "a"
    last.depends_on = ["a"]
    last.bind_slots["poi_id"] = "a.selected.id"
    assert case.grade(plan.model_dump_json()) == "pass"
    case.states["t1"]["slots"]["selection"] = 2
    assert case.grade(plan.model_dump_json()) == "value"
    assert case.grade("bad") == "invalid"
