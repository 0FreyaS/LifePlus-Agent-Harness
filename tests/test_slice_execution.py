from evaluations.slice_cases import fresh_slice
from evaluations.slice_execution import run_local


async def test_readback_confirms_one_and_only_one_cancellation_in_real_sqlite():
    a = fresh_slice("ordinal", 0, 0)
    b = fresh_slice("ordinal", 0, 1)
    results = await run_local([("approved", a, a.gold), ("mismatch", a, b.gold)])
    assert results == dict(approved="verified", mismatch="blocked_by_grader")
    assert await run_local([("rejected", b, b.gold)], reject=True) == {"rejected": "rejected"}
