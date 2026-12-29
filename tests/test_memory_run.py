import pytest

from evaluations import memory_run as run
from evaluations.memory_replay import export, verify
from evaluations.openai_meter import Ledger, StopRun, NANO


def seed(path):
    config = dict(models=list(run.MODELS), source=run.source_digest(), cap=NANO, target=NANO // 2)
    ledger = Ledger(path, config)
    with ledger.db:
        ledger.db.executemany("INSERT INTO calls VALUES(?, 'x', 0, 0, '{}')", ((i,) for i in run.expected_ids()))
    ledger.close()


def test_full_replay_and_protocol_lock(monkeypatch, tmp_path):
    path = tmp_path / "journal"
    seed(path)
    monkeypatch.setattr(run, "BLOCKS", 1)
    ledger, target = run.continuation(path, False)
    monkeypatch.setattr(run, "send", lambda *_: (dict(low=1, high=2), "{}"))
    run.campaign(ledger, object(), target)
    rows = [r for r in ledger.entries() if r]
    final = [r for r in rows if "/final/" in r["id"]]
    assert len(final) < 2 * 16 * 4
    assert sum(len(r["score"]["arms"]) for r in final) == 128
    ledger.close()
    marks = export(path)
    assert sum(verify(card)["observations"] for card in marks.values()) == len(rows)
    with pytest.raises(StopRun):
        run.continuation(path, False)
    ledger, target = run.continuation(path, True)
    monkeypatch.setattr(run, "send", lambda *_: pytest.fail("duplicate call"))
    run.campaign(ledger, object(), target)
    assert ledger.totals() == (len(rows), len(rows) * 2, 0)
    ledger.close()
    monkeypatch.setattr(run, "phase_spec", lambda: "changed")
    with pytest.raises(StopRun):
        run.continuation(path, True)


def test_pending_or_partial_phase_blocks_start(tmp_path):
    path = tmp_path / "journal"
    seed(path)
    with run.sqlite3.connect(path) as db:
        db.execute("UPDATE calls SET data=NULL WHERE rowid=1")
    with pytest.raises(StopRun):
        run.continuation(path, False)
    with run.sqlite3.connect(path) as db:
        db.execute("DELETE FROM calls WHERE rowid=1")
    with pytest.raises(StopRun):
        run.continuation(path, False)
