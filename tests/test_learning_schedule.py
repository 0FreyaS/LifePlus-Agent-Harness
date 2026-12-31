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



def test_deferred_progress_expires_without_installing_partial_or_unverified_rules():
    initial, _ = fit(curriculum(104))
    original = deepcopy(initial)
    dev = schedule.evaluation(5000)
    gates = [schedule.evaluation(n) for n in (6000, 6100, 6200)]

    def plan(*_):
        return [("route", "content")], 1

    for gaps, staged in [(range(1, 13), False), (range(3, 13), True), ((3, 4, 6, 7, 8, 10, 11, 12), True)]:
        agent, history = schedule.practice(initial, dev, gates, 7000, Random(1), "reassign", planner=plan,
                                            missing=frozenset(gaps), defer_neutral=True)
        assert [r["staged"] for r in history] == [staged, False, False]
        assert not any(r["accepted"] for r in history)
        assert agent == initial == original
    # No changes may be staged if the gate is neutral only because it did not
    # exercise a new executable rule. A final batch may never be staged either.
    valid = [s for s in gates[0] if s.kind == "valid"]
    _, history = schedule.practice(initial, dev, [valid, valid], 7000, Random(1), "reassign",
                                   planner=plan, defer_neutral=True)
    assert not any(row["staged"] or row["accepted"] for row in history)
    with pytest.raises(ValueError):
        schedule.practice(initial, dev, gates, 7000, Random(1), "stop", defer_neutral=True)


@pytest.mark.parametrize("violation", ["lost", "errors"])
def test_previous_gate_can_only_veto_a_deferred_batch(monkeypatch, violation):
    initial, _ = fit(curriculum(104))
    dev = schedule.evaluation(5000)
    gates = [schedule.evaluation(n) for n in (6000, 6100)]
    inspect = schedule.inspect
    calls = []

    def recheck(engine, gate):
        assert gate is gates[0] or gate is gates[1]
        result = inspect(engine, gate)
        calls.append(gate is gates[0])
        if gate is gates[0] and engine.skills != initial.skills:
            if violation == "lost":
                result[result.index("correct")] = "uncovered"
            else:
                result[result.index("protected")] = "unsafe"
        return result

    monkeypatch.setattr(schedule, "inspect", recheck)
    agent, history = schedule.practice(initial, dev, gates, 7000, Random(1), "reassign",
                                       planner=lambda *_: ([("route", "content")], 1),
                                       missing=frozenset({4}), defer_neutral=True)
    assert calls == [True, True, False, False, True, True]
    assert history[0]["staged"] and history[1]["gained"] > 0
    assert history[1]["recheck"][violation] == 1
    assert not history[1]["accepted"] and agent == initial
