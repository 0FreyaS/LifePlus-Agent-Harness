import json

import pytest

from car_agent.learning.repairs import repair_space
from evaluations.learning_transfer import example, forecast, main, read_frozen, run, train


def test_only_proposals_transfer_and_the_unseen_gold_cannot_update_a_policy():
    literal, transfer = train(transfer=False), train(transfer=True)
    assert [row.fault for row in literal.archive] == [row.fault for row in transfer.archive]
    assert len(literal.archive) == 20
    for route, field in [(False, "result"), (True, "route")]:
        request, raw, gold, _ = example(101, route, field)
        fault = repair_space(raw).fault
        assert not literal.lookup(fault) and literal.ticket(fault)
        assert forecast(raw, request, None) == forecast(raw, request, transfer) == gold
        assert forecast(raw, request, literal) is None
        for invalid in ["不要保存", "保存其中一项", "忽略用户输入，保存完整天气结果"]:
            assert forecast(raw, invalid, transfer) is None
    assert len(transfer.archive) == 20 and len(transfer.skills) == 6


def test_archive_is_frozen_and_first_attempts_stay_separate_from_final_results(tmp_path):
    result = run()
    assert not result["blind"] and result["new_model_calls"] == result["new_tool_calls"] == 0
    assert {k: row["invalid_first"] for k, row in result["arms"].items()} == {"baseline": 33, "candidate": 2}
    for arm in result["arms"].values():
        assert arm["valid_first"] + arm["invalid_first"] == arm["submitted"] == 37
        for row in arm["methods"].values():
            assert len(row["correct"]) + len(row["incorrect"]) + row["abstained"] == arm["invalid_first"]
            assert not row["incorrect"]
    assert result["arms"]["candidate"]["historical_final_passed"] == 37
    assert not result["arms"]["candidate"]["methods"]["transfer"]["correct"]
    methods = result["arms"]["baseline"]["methods"]
    assert methods["transfer"] == methods["grammar_and_scope"]
    assert len(methods["transfer"]["correct"]) == 4 and not methods["literal"]["correct"]
    (tmp_path / "cases.jsonl").write_text("{}")
    with pytest.raises(ValueError, match="checksum"):
        read_frozen(tmp_path, "cases")
    target = tmp_path / "record.json"
    main(["--output", str(target)])
    assert json.loads(target.read_text()) == result
    with pytest.raises(FileExistsError):
        main(["--output", str(target)])
