from collections import deque
from contextlib import closing
import threading

import pytest

from evaluations import memory_parallel as parallel
from evaluations import memory_run as serial
from evaluations.memory_policy import Policy
from evaluations.openai_meter import Ledger, NANO, StopRun


def queue():
    return deque(next(parallel.jobs(serial.MODELS[1], case, {"empty": Policy()}, 0))
                 for case in serial.cases("final", 0))


def test_reserve_wave_is_atomic_and_respects_both_limits(tmp_path):
    pending = queue()
    with closing(Ledger(tmp_path/"j", {"cap": NANO})) as ledger:
        ledger.db.execute(parallel.WAVES)
        with pytest.raises(ValueError):
            parallel.reserve_wave(ledger, pending, NANO, 5, "v1")
        wave = parallel.reserve_wave(ledger, pending, NANO, 4, "v1")
        assert len(wave) == 4
        assert ledger.totals() == (0, sum(job.maximum for job in wave), 4)
        with pytest.raises(StopRun, match="Unsettled"):
            parallel.reserve_wave(ledger, pending, NANO, 4, "v1")
    bound = pending[0].maximum
    with closing(Ledger(tmp_path/"smaller", {"cap": bound - 1})) as ledger:
        ledger.db.execute(parallel.WAVES)
        with pytest.raises(StopRun, match="exceeds"):
            parallel.reserve_wave(ledger, pending, bound-1, 4, "v1")
        assert ledger.totals() == (0, 0, 0)
    with closing(Ledger(tmp_path/"near", {"cap": NANO})) as ledger:
        ledger.db.execute(parallel.WAVES)
        assert len(parallel.reserve_wave(ledger, pending, 1, 4, "v1")) == 1


def test_parallel_tail_matches_serial_including_identical_prompts(monkeypatch, tmp_path):
    monkeypatch.setattr(serial, "BLOCKS", 1)
    monkeypatch.setattr(parallel, "BLOCKS", 1)
    sent = []
    barrier = threading.Barrier(4, timeout=10)

    def mock(_, body):
        return {"low": 1, "high": 2}, "{}"

    def concurrent(_, body):
        sent.append(body)
        if len(sent) <= 4:
            barrier.wait()
        return mock(_, body)

    monkeypatch.setattr(serial, "send", mock)
    monkeypatch.setattr(parallel, "send", concurrent)
    with closing(Ledger(tmp_path/"serial", {"cap": NANO})) as ledger:
        serial.campaign(ledger, object(), NANO)
        expected = ledger.entries()
    with closing(Ledger(tmp_path/"parallel", {"cap": NANO})) as ledger:
        with pytest.raises(StopRun, match="serial validation"):
            parallel.campaign(ledger, object(), NANO)
        prefix = next(i for i, r in enumerate(expected) if "/final/" in r["id"]) + 5
        with pytest.raises(StopRun, match="Target reached"):
            serial.campaign(ledger, object(), prefix)
        parallel.campaign(ledger, object(), NANO)
        assert ledger.entries() == expected
        parallel.campaign(ledger, object(), NANO)
        assert len(sent) == len(expected) - prefix
        ledger.db.execute("UPDATE calls SET fingerprint='changed' WHERE rowid=2")
        with pytest.raises(StopRun, match="prefix"):
            parallel.campaign(ledger, object(), NANO)


def test_single_worker_error_settles_peers_then_stops(monkeypatch, tmp_path):
    pending = queue()
    first = pending[0].body
    monkeypatch.setattr(parallel, "remaining", lambda _: [(0, pending)])

    def fail_one(_, body):
        if body == first:
            raise StopRun("lost")
        return {"low": 1, "high": 2}, "{}"

    monkeypatch.setattr(parallel, "send", fail_one)
    with closing(Ledger(tmp_path/"j", {"cap": NANO})) as ledger:
        with pytest.raises(StopRun, match="lost"):
            parallel.campaign(ledger, object(), NANO)
        assert ledger.totals() == (3, 6 + pending[0].maximum, 1)
        with pytest.raises(StopRun, match="Unsettled"):
            parallel.campaign(ledger, object(), NANO)


def test_only_missing_members_of_last_wave_can_be_censored(tmp_path):
    from evaluations.memory_interruption import trailing_request

    q = queue()
    with closing(Ledger(tmp_path/"j", {"cap": NANO})) as ledger:
        ledger.db.execute(parallel.WAVES)
        source = parallel.sha256(parallel.Path(parallel.__file__).read_bytes()).hexdigest()
        wave = parallel.reserve_wave(ledger, q, NANO, 4, source)
        for job in wave[2:]:
            ledger.finish(job.key, dict(low=1, high=2), {})
        assert trailing_request(ledger.db, wave[0].key)[3] == wave[0].maximum
        with pytest.raises(StopRun):
            trailing_request(ledger.db, wave[3].key)
        ledger.db.execute("UPDATE memory_waves SET wave='another' WHERE id=?", (wave[1].key,))
        with pytest.raises(StopRun):
            trailing_request(ledger.db, wave[0].key)
