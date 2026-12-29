from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from random import Random

import pytest

from car_agent.learning.replay import curriculum, fit
from evaluations import learning_lab as lab


def test_client_embeds_only_scores_from_the_published_held_out_orders():
    root = Path(__file__).resolve().parents[1]
    archived = json.loads((root / "evaluations/learning/13-new-orders.json").read_text())
    public = json.loads((root / "frontend/src/practiceStudy.json").read_text())
    assert lab.snapshot(archived) == public
    assert public["practice"] == 16 and public["first"] == 32
    assert all(len(series) == 32 for series in public["scores"].values())
    assert public["controls"] == 21 and public["errors"] == 0


def test_gate_requires_an_improvement_and_preserves_every_success_and_control():
    before = ["uncovered", "correct", "protected"]
    assert lab.decision(before, ["correct", "correct", "protected"])["accepted"]
    for proposal in [before, ["correct", "at_limit", "protected"], ["correct", "correct", "unsafe"],
                     ["incorrect", "correct", "protected"]]:
        assert not lab.decision(before, proposal)["accepted"]
    with pytest.raises(ValueError):
        lab.decision(before, ["correct"])


def test_invalid_teacher_and_duplicate_sessions_cannot_train_or_create_positive_trajectories():
    initial, _ = fit(curriculum())
    probe = lab.make(5012, "destination", "name")
    changed = replace(probe, evidence={})
    with pytest.raises(ValueError, match="Unverified"):
        lab.teach(initial, [changed])
    assert len(initial.archive) == 23
    assert len(lab.teach(initial, [probe])) == 1
    with pytest.raises(ValueError, match="new repair"):
        lab.teach(initial, [probe])


def test_search_and_rejected_batch_never_mutate_the_deployed_parent():
    initial, _ = fit(curriculum())
    before = deepcopy(initial)
    dev = lab.evaluation(8000)
    guard = [s for s in lab.evaluation(9000) if s.kind == "valid"]
    candidate, history, records = lab.improve(initial, dev, [guard], 39100, Random(0), method="diagnosed")
    assert not history[0]["accepted"] and all(not r["accepted_batch"] for r in records)
    assert initial == candidate == before


def test_filter_avoids_an_impossible_new_group_without_blocking_receipt_aliases():
    engine, _ = fit(curriculum())
    dev = lab.evaluation(8000)
    for i, family in enumerate(("anchor", "destination", "origin")):
        lab.teach(engine, [lab.make(9500 + 4 * i + n, family, "name") for n in range(4)])
    assert len(engine.programs) == engine.program_limit
    ranked = lab.prioritize(engine, dev, set())
    assert {item["topic"][0] for item in ranked} == {"weather"}
    assert lab.prioritize(engine, dev, set(), capacity=False)[0]["topic"][0] == "route"


def test_retirement_increases_the_estimate_and_old_experience_does_not_count_again():
    engine, _ = fit(curriculum(7))
    dev = lab.evaluation(8000)
    def estimate(fresh):
        ranked = lab.prioritize(engine, dev, set(), fresh=fresh)
        return {row["topic"]: row["estimated_lessons"] for row in ranked}
    topic = ("destination", "location")
    assert estimate(False)[topic] == 2
    assert estimate(True)[topic] == 5
    lab.teach(engine, [lab.make(10000 + i, *topic) for i in range(4)])
    assert estimate(True)[topic] == 1
    lab.teach(engine, [lab.make(10004, *topic)])
    assert topic not in estimate(True)


def test_test_set_is_constructed_only_after_search_and_no_evaluation_row_appears_in_export(monkeypatch):
    real_search, real_tasks = lab.improve, lab.evaluation
    searches, splits = [], set()

    def search(*args, **kwargs):
        assert "final" not in searches
        searches.append(kwargs["method"])
        return real_search(*args, **kwargs)

    def tasks(start, *, final=False):
        if final:
            assert {"random_examples", "random_topic", "diagnosed"} <= set(searches)
            searches.append("final")
        samples = real_tasks(start, final=final)
        for s in samples:
            assert s.probe.key not in splits
            splits.add(s.probe.key)
        return samples

    monkeypatch.setattr(lab, "improve", search)
    monkeypatch.setattr(lab, "evaluation", tasks)
    result, rows = lab.run()
    assert searches[-1] == "final"
    assert result["held_out"] == 60 and result["kinds"]["repair"] == 39
    assert result["scores"]["diagnosed"]["correct"] > result["scores"]["initial"]["correct"]
    for scores in result["scores"].values():
        assert scores["protected"] == 21 and not ({"incorrect", "unsafe"} & scores.keys())
    assert len(rows) == lab.ROUNDS * lab.BATCH
    assert not {r["id"] for r in rows} & splits
    assert all(r["source"] == "synthetic_practice" and r["evidence"]["mode"] == "demo" for r in rows)


def test_practice_export_is_reproducible_and_never_overwrites_other_files(tmp_path, capsys):
    path = tmp_path / "sample.jsonl"
    lab.main(["--seeds", "1", "--practice", str(path)])
    report = json.loads(capsys.readouterr().out)
    assert sha256(path.read_bytes()).hexdigest() == report["practice_sha256"]
    assert all(stats["labels"] in {0, 16} for stats in report["metrics"].values())
    assert report["model_calls"] == 0 and report["tool_calls"] == 0
    assert lab.experiment(1)[1] == path.read_text()
    with pytest.raises(FileExistsError):
        lab.main(["--seeds", "1", "--practice", str(path)])
