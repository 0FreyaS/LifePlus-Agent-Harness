from copy import deepcopy
import json
from random import Random

import pytest

from car_agent.learning.replay import curriculum, fit
from evaluations import learning_schedule as schedule


def test_early_stop_keeps_round_ids_and_reassignment_can_use_the_open_slot(monkeypatch):
    original = schedule.make
    requested = []

    def record(number, *topic):
        requested.append((number, topic))
        return original(number, *topic)

    monkeypatch.setattr(schedule, "make", record)
    initial, _ = fit(curriculum(33))
    frozen = deepcopy(initial)
    dev = schedule.evaluation(10000)
    gates = [schedule.evaluation(11000), schedule.evaluation(12000)]
    _, history = schedule.practice(initial, dev, gates, 13000, Random(32), "stop")
    assert [n for n, _ in requested] == [13000, 13001, 13002, 13004, 13005, 13006]
    assert all(r["accepted"] and r["scans"] == 1 for r in history)
    requested.clear()
    _, history = schedule.practice(initial, dev, gates, 13000, Random(32), "reassign")
    assert [n for n, _ in requested] == list(range(13000, 13008))
    # The fourth teacher label now helps a second topic in the same gated copy.
    assert requested[2][1] != requested[3][1] == requested[4][1]
    assert history[0]["scans"] == 2 and history[0]["gained"] == 2
    assert initial == frozen


@pytest.mark.parametrize("method", schedule.SCHEDULES)
def test_no_unverified_or_partial_changes_escape_from_a_rejected_copy(method):
    initial, _ = fit(curriculum(33))
    frozen = deepcopy(initial)
    dev = schedule.evaluation(5000)
    gate = [s for s in schedule.evaluation(6000) if s.kind == "valid"]
    after, history = schedule.practice(initial, dev, [gate], 7000, Random(32), method)
    assert initial == after == frozen
    assert history[0]["accepted"] is False and history[0]["gained"] == 0


def test_frozen_tasks_are_created_after_all_schedules_and_never_used_for_teaching(monkeypatch):
    events, test_ids, lesson_ids = [], set(), set()
    original, evaluation, teach = schedule.practice, schedule.evaluation, schedule.teach

    def watch(*args, **kwargs):
        assert not test_ids
        events.append(args[-1])
        return original(*args, **kwargs)

    def tasks(start, *, final=False):
        group = evaluation(start, final=final)
        if final:
            assert tuple(events) == schedule.SCHEDULES
            test_ids.update(s.probe.key for s in group)
        return group

    def record(agent, examples):
        assert not test_ids and len(examples) == 1
        lesson_ids.add(examples[0].key)
        return teach(agent, examples)

    monkeypatch.setattr(schedule, "practice", watch)
    monkeypatch.setattr(schedule, "evaluation", tasks)
    monkeypatch.setattr(schedule, "teach", record)
    result = schedule.run(32)
    assert lesson_ids and len(test_ids) == 60 and not test_ids & lesson_ids
    for score in result["scores"].values():
        assert score["labels"] <= 16 and score["protected"] == 21 and score["errors"] == 0
    assert result["scores"]["stop"]["labels"] < result["scores"]["fixed"]["labels"]
    assert result["paired"]["stop_vs_fixed"] == {"gained": 0, "lost": 0, "delta": 0}


def test_equal_totals_do_not_hide_losses_and_reports_are_append_only(tmp_path, capsys):
    assert schedule.compare(["correct", "uncovered"], ["at_limit", "correct"]) == {
        "gained": 1, "lost": 1, "delta": 0}
    with pytest.raises(ValueError):
        schedule.compare(["correct"], [])
    with pytest.raises(ValueError):
        schedule.experiment(0, 0)
    with pytest.raises(ValueError):
        schedule.practice(None, [], [], 100, Random(0), "unknown")
    path = tmp_path / "out.json"
    args = ["--seeds", "1", "--start-seed", "32", "--output", str(path)]
    schedule.main(args)
    report = json.loads(capsys.readouterr().out)
    assert report["model_calls"] == report["tool_calls"] == 0
    assert json.loads(path.read_bytes()) == report
    with pytest.raises(FileExistsError):
        schedule.main(args)
