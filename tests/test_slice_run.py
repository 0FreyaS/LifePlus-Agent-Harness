from contextlib import closing
from pathlib import Path
import json
import sqlite3

import pytest

from evaluations.panel_report import decode
from evaluations import slice_run as runner

EXPECTED = ((1, 16_000_000_000, 16_000_000_000), (3680, 3680))


def setup(path):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE calls(fingerprint TEXT, low INTEGER, high INTEGER, data TEXT)")
        db.execute("INSERT INTO calls VALUES('old',16000000000,16000000000,'ok')")
    db = runner.main.initialize(path, expected=EXPECTED[0], resume=False)
    cards = json.loads((Path(__file__).parents[1]/"evaluations/learning/27-panel-v2.json").read_text())
    with db:
        for m, card in cards.items():
            for k, row in decode(card).items():
                for arm, mark in row.items():
                    name = f"{m}/{k}/{arm}"
                    db.execute("INSERT INTO panel_calls(id,fingerprint,low,high,mark,wave) VALUES(?,?,1,1,?,?)",
                               (name, name, mark, name))
    return db


def test_exact_focused_cap_and_no_repeated_dispatch(tmp_path, monkeypatch):
    outcomes = []
    def send(_, body):
        outcomes.append(json.dumps(body))
        return dict(low=1, high=1), "{}"
    monkeypatch.setattr(runner, "send", send)
    with closing(setup(tmp_path/"trial")) as db:
        runner.execute(db, tmp_path, object(), EXPECTED)
        assert len(outcomes) == len(set(outcomes)) == 144
        assert runner.main.totals(db) == (3824, 0, 3824, 3824)
        with pytest.raises(runner.StopRun):
            runner.execute(db, tmp_path, object(), EXPECTED)
    assert len(outcomes) == 144


def test_lost_charge_or_exhausted_subcap_cannot_borrow_from_previous_phase(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "LIMIT", 1)
    monkeypatch.setattr(runner, "send", lambda *_: pytest.fail("unexpected request"))
    with closing(setup(tmp_path/"trial")) as db:
        with pytest.raises(runner.StopRun):
            runner.execute(db, tmp_path, object(), EXPECTED)
        assert runner.main.totals(db) == (3680, 0, 3680, 3680)
