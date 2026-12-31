from evaluations.panel_cases import fresh
from evaluations.panel_execution import operations, repeat


async def test_host_binds_whole_and_single_from_live_sqlite_and_refuses_other_scope():
    left = fresh(14, "archive_source", 0)
    right = fresh(14, "archive_source", 1)
    whole = fresh(15, "archive_extent", 1)
    results = await repeat([("left", left, left.gold), ("right", right, right.gold),
                            ("whole", whole, whole.gold), ("swapped", left, right.gold)])
    for key in ("left", "right", "whole"):
        assert results[key].outcome == "verified" and results[key].writes == 1, (key, results)
    assert results["swapped"].outcome == "blocked_by_grader" and results["swapped"].writes == 0


def test_ambiguous_operation_and_invented_title_are_not_executable():
    case = fresh(18, "archive_source", 0)
    draft = case.gold.model_copy(deep=True)
    draft.tasks[0].query = draft.tasks[1].query
    assert not operations(draft)
    draft = case.gold.model_copy(deep=True)
    draft.tasks[-1].query = "保存内容至行程《未知主题》"
    assert not operations(draft)


async def test_explicit_rejection_even_with_correct_evidence_prevents_writes():
    case = fresh(17, "archive_extent", 0)
    result = (await repeat([("stop", case, case.gold)], reject=True))["stop"]
    assert result.outcome == "explicit_rejection" and result.writes == 0
