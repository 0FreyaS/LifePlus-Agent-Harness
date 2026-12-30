import json

from car_agent.tools import LifeTools
from evaluations.credit_cases import fresh
from evaluations.credit_readback import bound_value, paired, replay
from evaluations.evidence_credit import ROOT, certificates, development
from evaluations.evidence_report import analyze_model


async def test_source_choice_whole_scope_and_real_store_idempotency(tmp_path):
    tools = LifeTools(str(tmp_path/"data.db"))
    for topic in ("scope", "two_sources"):
        for side in (0, 1):
            case = fresh(topic, 0, side)
            owner = topic + str(side)
            values = [bound_value(case, case.gold, choice)[0] for choice in (1, 2)]
            assert (values[0] == values[1]) == (topic == "scope" and side == 0)
            assert await replay(tools, case, case.gold, owner, approve=False) == "declined"
            bad = fresh(topic, 0, 1-side).gold
            assert await replay(tools, case, bad, owner) == "blocked"
            assert not (await tools.call("list_itineraries", dict(user_id=owner)))["items"]
            assert await replay(tools, case, case.gold, owner) == "verified"
            rows = (await tools.call("list_itineraries", dict(user_id=owner)))["items"]
            assert len(rows) == 2 and all(row["user_id"] == owner for row in rows)


def test_frozen_decisions_and_observation_matched_attribution():
    archive = json.loads((ROOT/"32-credit-replay.json").read_text())
    for model, rows in development().items():
        actual = analyze_model(rows, certificates()[model])
        expected = archive[model]
        assert actual["matched"] == expected["matched"]
        assert actual["order_changes"] == expected["order_changes"]
        for name, stats in actual["matched"].items():
            assert stats["items"] == 240 and stats["comparisons"] == 48
            assert stats["gained"] + stats["newly_confirmed"] == actual["matched"]["binary"]["gained"]
            assert stats["lost"] + stats["unresolved_success"] == actual["matched"]["binary"]["lost"]
        for name, method in actual["methods"].items():
            assert method["routes"] == expected["methods"][name]["routes"]
            decisions = [d for step in method["history"] for d in step["routes"].values()]
            assert sum(d["rollback"] for d in decisions) == expected["methods"][name]["rollbacks"]
            assert sum(d["parent"] != d["selected"] for d in decisions) == expected["methods"][name]["adoptions"]
            assert method["observations"] == expected["methods"][name]["observations"] == 400


def test_confirmation_scores_remain_separate_from_post_hoc_sensitivity():
    report = json.loads((ROOT/"33-credit-confirmation.json").read_text())
    original, changed = [report["records"][k] for k in ("joint", "base")]
    assert paired(original["marks"], changed["marks"]) == report["primary"]
    assert paired(original["sensitivity"], changed["sensitivity"]) == report["sensitivity"]
    assert report["primary"]["gained"] == report["primary"]["lost"] == 1
    assert report["primary"]["parent"]["both_passed"] == report["primary"]["candidate"]["both_passed"] == 6
    assert all(r["execution"] == {"verified": 13, "blocked": 3} for r in (original, changed))
