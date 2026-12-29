from random import Random

from car_agent.learning.evolution import Episode, EvolvingRepairs
from car_agent.learning.repairs import DEFER
from evaluations.learning_latency import check, history, Exhaustive


def test_repeated_matches_stop_scanning_but_the_next_contradiction_still_withdraws(monkeypatch):
    engine = EvolvingRepairs()
    calls = []
    original = engine.lookup

    def lookup(fault):
        calls.append(fault)
        return original(fault)

    rows = history(False)
    monkeypatch.setattr(engine, "lookup", lookup)
    for row in rows:
        engine.observe(row)
    assert engine.version == 4
    assert len(calls) < 2 * len(rows)
    assert not engine.unresolved
    engine.observe(Episode(len(rows) + 1, "negative", rows[0].fault, DEFER))
    assert not engine.skills and not engine.unresolved


def test_optimized_replay_agrees_with_exhaustive_search_after_each_observation_and_withdrawal():
    fixtures = history(True)
    check(fixtures)
    for seed in range(16):
        rng = Random(seed)
        before, after = Exhaustive(), EvolvingRepairs()
        for seq in range(1, 129):
            if before.skills and rng.random() < 0.06:
                version, _ = rng.choice(before.skills)
                assert before.retire(seq, version, "manual")
                assert after.retire(seq, version, "manual")
            else:
                probe = rng.choice(fixtures)
                ticket = before.ticket(probe.fault) if rng.random() > 0.15 else ""
                edit = probe.edit if rng.random() > 0.05 else DEFER
                episode = Episode(seq, str(rng.randrange(100)), probe.fault, edit, ticket)
                before.observe(episode)
                after.observe(episode)
            assert before.summary() == after.summary()
            assert before.changes == after.changes and before.trials == after.trials
            assert before.anchors == after.anchors and before.floors == after.floors
