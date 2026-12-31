from evaluations.slice_cases import fresh_slice
from evaluations.slice_execution import run_local


async def test_readback_confirms_one_and_only_one_cancellation_in_real_sqlite():
    a = fresh_slice("ordinal", 0, 0)
    b = fresh_slice("ordinal", 0, 1)
    results = await run_local([("approved", a, a.gold), ("mismatch", a, b.gold)])
    assert results == dict(approved="verified", mismatch="blocked_by_grader")
    assert await run_local([("rejected", b, b.gold)], reject=True) == {"rejected": "rejected"}


async def test_local_readback_is_not_tied_to_one_templates_task_names():
    from evaluations.panel_cases import fresh
    from evaluations.panel_robustness import rename

    case = fresh(4, "ordinal", 0)
    plan = rename(case.gold)
    # Normalize to the same topological order used by the host.
    normalized = type(plan).model_validate_json(plan.model_dump_json())
    assert await run_local([("renamed", case, normalized)]) == {"renamed": "verified"}
