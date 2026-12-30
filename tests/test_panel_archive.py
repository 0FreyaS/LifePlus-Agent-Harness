from collections import Counter
import json
from pathlib import Path

from evaluations.panel_report import MODELS, summarize
from evaluations.panel_robustness import sensitivity

ROOT = Path(__file__).resolve().parents[1] / "evaluations/learning"


def test_paid_v2_categories_rebuild_frozen_decisions_and_order_sensitivity():
    cards = json.loads((ROOT/"27-panel-v2.json").read_text())
    report = json.loads((ROOT/"28-panel-audit.json").read_text())
    assert report["accounting"]["overall"]["calls"] == 3680
    for model, score, baseline, fixed in zip(MODELS, (77, 47), (60, 37), (81, 61), strict=True):
        result = summarize(cards[model])
        assert result["skipped_pairs"] == 0 and result["total"]["pairs"] == 60
        methods = result["total"]["methods"]
        assert methods["full"]["passed"] == score
        assert methods["base"]["passed"] == baseline
        assert methods["fixed_order"]["passed"] == fixed
        assert methods["fixed_order"]["distinct"] == 36
        for row in methods.values():
            assert row["gained"] - row["lost"] == score - row["passed"]
            assert row["gained"] + row["lost"] <= row["distinct"]
            assert row["gained_pairs"] - row["lost_pairs"] == methods["full"]["both_passed"] - row["both_passed"]
        assert sensitivity(cards[model])["stats"] == report["orders"][model]
        mutations = sum((Counter(v) for v in report["mutations"][model].values()), Counter())
        assert mutations["renamed_changed"] == 0 and mutations["contradictions"] == mutations["swap_semantic"]
        for entries in report["local_replay"]["summary"][model].values():
            assert sum(entries.values()) == 24
