import sqlite3
from contextlib import closing

import pytest

from evaluations import credit_confirm as run


def stub(monkeypatch):
    monkeypatch.setattr(run, "check_previous", lambda _: None)
    db = sqlite3.connect(":memory:")
    for name in ("calls", "panel_calls"):
        db.execute(f"CREATE TABLE {name}(fingerprint TEXT)")
    return db


def test_every_input_is_unique_and_previously_billed_prompts_are_blocked(monkeypatch, tmp_path):
    jobs = list(run.schedule())
    assert len({j.digest for j in jobs}) == len(jobs) == 32
    with closing(stub(monkeypatch)) as db:
        with db:
            db.execute("INSERT INTO panel_calls VALUES(?)", (jobs[2].digest,))
        with pytest.raises(run.StopRun, match="repeated"):
            run.start(db, jobs)
    sent = []
    def send(_, body):
        sent.append(body)
        return {"low": 2, "high": 3}, "not a plan"
    monkeypatch.setattr(run, "send", send)
    with closing(stub(monkeypatch)) as db:
        run.run(db, tmp_path/"plans", object())
        assert db.execute("SELECT count(mark),sum(low),sum(high) FROM credit_calls").fetchone() == (32,64,96)
        with pytest.raises(run.StopRun, match="already"):
            run.run(db, tmp_path/"plans", object())
        assert len(sent) == 32


@pytest.mark.parametrize("guard", ["CAP", "CUMULATIVE"])
def test_guard_applies_before_dispatch(monkeypatch, guard):
    monkeypatch.setattr(run, guard, 1)
    jobs = list(run.schedule())
    with closing(stub(monkeypatch)) as db:
        run.start(db, jobs)
        with pytest.raises(run.StopRun, match="Budget"):
            run.admit(db, jobs, 0)
        assert db.execute("SELECT count(*) FROM credit_calls").fetchone()[0] == 0


def test_unknown_usage_is_not_retried_or_released(monkeypatch):
    jobs = list(run.schedule())
    with closing(stub(monkeypatch)) as db:
        run.start(db, jobs)
        assert len(run.admit(db, jobs, 0)) == 1
        for n in (0, 1):
            with pytest.raises(run.StopRun):
                run.admit(db, jobs, n)
        assert db.execute("SELECT high FROM credit_calls").fetchone()[0] == run.reserve(jobs[0].body)
