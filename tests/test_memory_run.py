import json
import sqlite3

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
    with sqlite3.connect(path) as db:
        db.execute("UPDATE calls SET data=NULL WHERE rowid=1")
    with pytest.raises(StopRun):
        run.continuation(path, False)
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM calls WHERE rowid=1")
    with pytest.raises(StopRun):
        run.continuation(path, False)


def test_only_verified_local_teaching_examples_are_sent(monkeypatch, tmp_path):
    """No echoing teacher output and no held-out or other-model examples."""
    monkeypatch.setattr(run, "BLOCKS", 1)
    path = tmp_path / "pair"
    seed(path)
    ledger, target = run.continuation(path, False)
    catalog = {c.request: c for split in ("teach", "check", "final")
               for n in range(3 if split != "final" else 1) for c in run.cases(split, n)}
    observed = set()

    def provider(_, body):
        model, messages = body["model"], body["input"]
        query = messages[-1]["content"]
        item = catalog[query]
        signature = (model, json.dumps(messages))
        assert signature not in observed and messages[-1]["role"] == "user"
        observed.add(signature)
        for request, response in zip(messages[1:-1:2], messages[2:-1:2], strict=True):
            example = catalog[request["content"]]
            assert example.key.startswith("teach/") and example != item
            assert response == {"role": "assistant", "content": example.gold.model_dump_json(exclude_defaults=True)}
        if model == run.MODELS[0] and not item.key.startswith("final/"):
            assert len(messages) == 2
        raw = item.gold.model_dump_json()
        if model == run.MODELS[1] and len(messages) == 2:
            raw = "untrusted teacher output"
        return dict(low=1, high=1), raw

    monkeypatch.setattr(run, "send", provider)
    run.campaign(ledger, object(), target)
    ledger.close()
    cards = export(path)
    assert verify(cards[run.MODELS[0]])["history"][-1]["current"] == "empty"
    assert verify(cards[run.MODELS[1]])["history"][0]["accepted"] == "nearest"
    assert b"untrusted teacher output" not in path.read_bytes()


def test_target_and_unsettled_stop_before_another_request(monkeypatch, tmp_path):
    path = tmp_path / "journal"
    seed(path)
    ledger, _ = run.continuation(path, False)
    calls = []

    def provider(_, body):
        calls.append(body["model"])
        return dict(low=1, high=1), "{}"

    monkeypatch.setattr(run, "send", provider)
    with pytest.raises(StopRun, match="Target reached"):
        run.campaign(ledger, object(), 1)
    assert len(calls) == 1 and ledger.totals() == (1, 1, 0)

    def interrupt(_, body):
        raise StopRun("Unknown cost")

    monkeypatch.setattr(run, "send", interrupt)
    with pytest.raises(StopRun, match="Unknown cost"):
        run.campaign(ledger, object(), 2)
    low, high, pending = ledger.totals()
    assert low == 1 and high > 1 and pending == 1
    ledger.close()
    with pytest.raises(StopRun, match="unsettled"):
        run.continuation(path, True)


def test_explicit_final_loss_is_never_retried_or_counted_as_a_failure(monkeypatch, tmp_path):
    from evaluations.memory_interruption import reconcile
    from evaluations.memory_report import usage
    from evaluations.memory_study import study

    path = tmp_path / "loss"
    seed(path)
    monkeypatch.setattr(run, "BLOCKS", 1)
    ledger, target = run.continuation(path, False)
    first = next(run.cases("final", 0))
    sent = set()

    def provider(_, body):
        message = json.dumps(body)
        assert message not in sent
        sent.add(message)
        if body["input"][-1]["content"] == first.request and not interrupted:
            interrupted.append(True)
            raise StopRun("Missing response")
        return dict(low=1, high=1), "{}"

    interrupted = []
    monkeypatch.setattr(run, "send", provider)
    with pytest.raises(StopRun, match="Missing response"):
        run.campaign(ledger, object(), target)
    key, digest, bound = ledger.db.execute("SELECT id,fingerprint,high FROM calls WHERE data IS NULL").fetchone()
    before = ledger.totals()
    ledger.close()
    assert not reconcile(path, key)["recorded"]
    with pytest.raises(StopRun):
        run.continuation(path, True)
    with pytest.raises(StopRun):
        reconcile(path, key + "-other", confirm_exited=True)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE calls SET high=high-1 WHERE id=?", (key,))
    with pytest.raises(StopRun, match="Maximum"):
        reconcile(path, key, confirm_exited=True)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE calls SET high=? WHERE id=?", (bound, key))
    assert reconcile(path, key, confirm_exited=True)["recorded"]
    with pytest.raises(StopRun):
        reconcile(path, key, confirm_exited=True)
    ledger, target = run.continuation(path, True)
    assert ledger.totals() == (*before[:2], 0)
    assert ledger.db.execute("SELECT fingerprint FROM calls WHERE id=?", (key,)).fetchone() == (digest,)
    run.campaign(ledger, object(), target)
    rows = [row for row in ledger.entries() if row]
    missing = [row for row in rows if row["score"]["verdict"] == "unobserved"]
    assert len(missing) == 1
    assert usage(missing)["calls"] == 0 and usage(missing)["unknown_max_usd"] == bound/NANO
    assert ledger.totals() == (len(sent)-1, len(sent)-1 + bound, 0)
    ledger.close()
    card = export(path)[key.split("/")[1]]
    derived = study(card)
    assert derived["unknown"] == 1
    assert derived["groups"]["seen"]["pairs"] == 5
    assert derived["groups"]["seen"]["excluded"] == 2
