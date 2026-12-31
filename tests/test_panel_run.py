from collections import deque
from contextlib import closing
import json
import sqlite3

import pytest

from evaluations import panel_run as run
from evaluations.openai_meter import StopRun, NANO

PRIOR = (1, 16*NANO, 16*NANO + 57_275_000)


def seed(path, prior=PRIOR):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE calls(id TEXT PRIMARY KEY, fingerprint TEXT, low INTEGER, high INTEGER, data TEXT)")
        db.execute("INSERT INTO calls VALUES ('v1','old',?,?,'private')", prior[1:])


def test_all_splits_are_guarded_replayed_and_never_resend(tmp_path, monkeypatch):
    file = tmp_path/"ledger"
    seed(file)
    # Use actual fixture content for the controlled transport, not network requests.
    truth = {c.request: c.gold.model_dump_json() for i in range(run.WAVES) for c in run.tasks(i)}
    def fake(_, body):
        return dict(low=1, high=2, elapsed_ms=1, input=1, output=1, reasoning=0,
                    cached=0, written=0, total=2), truth[body["input"][-1]["content"]]
    monkeypatch.setattr(run, "send", fake)
    with closing(run.initialize(file, expected=PRIOR, resume=False)) as db:
        run.run(db, object(), tmp_path/"panel-plans", PRIOR)
        assert run.totals(db) == (3680, 0, 3680, 7360)
        assert db.execute("SELECT count(*) FROM panel_calls WHERE mark='P'").fetchone() == (3680,)
        assert run.prior(db) == PRIOR
        assert db.execute("SELECT count(*) FROM panel_freeze").fetchone() == (2,)
    assert len(list((tmp_path/"panel-plans").glob("*.json"))) == 3680
    from evaluations.panel_report import audit, summarize
    cards, stats = audit(file)
    assert stats["calls"] == 3680
    for model in run.MODELS:
        assert stats["observations"][model]["replayed"] == 1840
        summary = summarize(cards[model])
        assert summary["total"]["pairs"] == 60
        assert summary["total"]["methods"]["full"]["both_passed"] == 60
    assert "列出提醒" not in json.dumps(cards, ensure_ascii=False)
    monkeypatch.setattr(run, "send", lambda *_: pytest.fail("resend"))
    with closing(run.initialize(file, expected=PRIOR, resume=True)) as db:
        run.run(db, object(), tmp_path/"panel-plans", PRIOR)
    with pytest.raises(StopRun):
        run.initialize(file, expected=PRIOR, resume=False)
    monkeypatch.setattr(run, "protocol", lambda: {"changed": True})
    with pytest.raises(StopRun):
        run.initialize(file, expected=PRIOR, resume=True)


def test_pending_old_charge_and_changed_prior_block_all_new_waves(tmp_path):
    path = tmp_path/"ledger"
    seed(path)
    with closing(run.initialize(path, expected=PRIOR, resume=False)) as db:
        queue = deque(run.trials(0, {m: run.Portfolio(()) for m in run.MODELS}))
        with db:
            db.execute("UPDATE calls SET data=NULL")
        with pytest.raises(StopRun):
            run.admit(db, queue, PRIOR)
        with db:
            db.execute("UPDATE calls SET data='private'")
        wave = run.admit(db, queue, PRIOR)
        assert len(wave) == 1 and run.totals(db)[1] == 1
        with pytest.raises(StopRun):
            run.admit(db, queue, PRIOR)
        job = wave[0]
        assert json.loads(db.execute("SELECT spec FROM panel_protocol").fetchone()[0])["prior"] == list(PRIOR)
        assert db.execute("SELECT high FROM panel_calls").fetchone()[0] == run.reserve(job.body)
    with pytest.raises(StopRun):
        run.initialize(path, expected=PRIOR, resume=True)


@pytest.mark.parametrize("low,high,limit", [(16*NANO, run.MAX_TOTAL - 1, run.MAX_INCREMENT),
                                            (16*NANO, 16*NANO, 1)])
def test_both_ceilings_include_every_reservation(tmp_path, monkeypatch, low, high, limit):
    expected = (1, low, high)
    monkeypatch.setattr(run, "MAX_INCREMENT", limit)
    f = tmp_path/"new"
    seed(f, expected)
    with closing(run.initialize(f, expected=expected, resume=False)) as db:
        queue = deque(run.trials(0, {m: run.Portfolio(()) for m in run.MODELS}))
        with pytest.raises(StopRun, match="Budget guard"):
            run.admit(db, queue, expected)
        assert run.totals(db) == (0, 0, 0, 0)
