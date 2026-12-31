import json
import pytest

from evaluations.clause_policy import fit
from evaluations.clause_replay import MARKS, decode
from evaluations.evidence_credit import ROOT, development
from evaluations.retrieval_study import VARIANTS, distribution, measure, relative


def test_paired_report_does_not_count_an_unknown_as_a_confirmed_error():
    a = relative("PPPSPS", "PSUPPP")
    assert a["gained"] == 2 and a["lost"] == 2
    assert a["confirmed_gain"] == 1 and a["confirmed_loss"] == 2
    assert a["pair_gain"] == 1 and a["pair_loss"] == 1
    assert distribution([a, a])["questions"]["ties"] == 2
    with pytest.raises(ValueError):
        relative("P", "S")


def test_a_next_round_intervention_does_not_report_a_gain_before_the_switch():
    source = next(iter(development().values()))
    synthetic = {k: {arm: mark if k.startswith("seed/") else "P" if arm == "check" else "B"
                     for arm, mark in row.items()} for k, row in source.items()}
    # No evidence for switching until the very last wave starts. Final choice
    # can change but the independent pre-wave observations cannot.
    for key in synthetic:
        if not key.startswith("seed/") and int(key.split("/")[1]) < 11:
            synthetic[key]["check"] = "B"
    out = measure(synthetic, {}, (0, 1, 2, 3))
    for method, behavior in out["behavior"].items():
        assert behavior["different"] == 0 and behavior["observed"] == 400
        assert out["metrics"]["scoped"]["policies"][method]["passed"] == 0
    assert out["metrics"]["v2"]["fixed"]["check"]["passed"] == 20
    assert any(b["switched"] for b in out["behavior"].values())


def test_archived_primary_orders_recompute_without_unobserved_feedback():
    rows = development()
    deltas = decode(json.loads(MARKS.read_text()), rows)
    full = json.loads((ROOT / "45-retrieval-study.json").read_text())
    previous = json.loads((ROOT / "40-clause-study.json").read_text())
    for model, d in rows.items():
        primary = measure(d, deltas[model], (0, 1, 2, 3))
        assert primary == full["models"][model]["primary"]
        for view, info in primary["metrics"].items():
            original = previous["models"][model]["primary"]["metrics"][view]["dual"]
            for field in ("passed", "pairs", "unknown"):
                assert info["policies"]["base/broad"][field] == original[field]
            for key, profile in info["policies"].items():
                origin = key.split("/")[0]
                effects, base = profile["vs_start"], info["fixed"][origin]
                assert profile["passed"] == base["passed"] + effects["gained"] - effects["lost"]
                assert profile["pairs"] == base["pairs"] + effects["pair_gain"] - effects["pair_loss"]
        for key in primary["behavior"]:
            initial, name = key.split("/")
            settings = dict(initial=initial, **VARIANTS[name])
            result = fit(d, deltas[model], **settings)
            seen = result[-1]
            assert len(seen) == 400
            masked = {k: {a: m if k.startswith("seed/") or (k, a) in seen else "?" for a, m in answers.items()}
                      for k, answers in d.items()}
            visible = {k: v for k, v in deltas[model].items() if k in seen}
            assert result == fit(masked, visible, **settings)
