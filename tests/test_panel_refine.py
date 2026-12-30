from copy import deepcopy
import json
from pathlib import Path
import pytest

from evaluations.panel_cases import tasks
from evaluations.panel_policy import round_inputs, Controller
from evaluations.panel_refine import refine, subroute
from evaluations.panel_report import MODELS, decode
from evaluations.slice_cases import fresh_slice


def test_overrides_are_local_and_hidden_grades_cannot_change_them():
    data = json.loads((Path(__file__).parents[1]/"evaluations/learning/27-panel-v2.json").read_text())
    previous = {c.request for i in range(20) for c in tasks(i)}
    fresh = set()
    for model, tags in zip(MODELS, ({"control"}, {"ordinal", "scope"}), strict=True):
        panel = decode(data[model])
        with pytest.raises(ValueError):
            refine(panel)
        dev = {k: v for k, v in panel.items() if not k.startswith("test/")}
        bank, patches = refine(dev)
        assert set(patches) == tags
        agent = Controller(bank)
        reads = set()
        def observe(k, a):
            reads.add((k, a))
            return dev[k][a]
        for i in range(4):
            agent.update(*round_inputs(i), observe)
        assert len(reads) == 400
        modified = deepcopy(dev)
        for k, marks in modified.items():
            for a in marks:
                if not k.startswith("seed/") and (k, a) not in reads:
                    marks[a] = "?"
        assert refine(modified) == (bank, patches)
        for tag, patch in patches.items():
            assert patch["candidate"] != patch["parent"]
            for i in range(12):
                for side in (0, 1):
                    c = fresh_slice(tag, i, side)
                    assert subroute(c.request) == tag
                    assert c.request not in (previous | fresh)
                    fresh.add(c.request)
                    assert c.grade(c.gold.model_dump_json()) == "pass"
                    other = fresh_slice(tag, i, 1-side)
                    opposite = c.gold.model_copy(deep=True)
                    opposite.tasks[-1].query = other.gold.tasks[-1].query
                    assert c.grade(opposite.model_dump_json()) == "semantic"
    assert len(fresh) == 72


def test_each_frozen_patch_is_evaluated_on_both_sides_and_loses_prior_success():
    from evaluations.slice_report import paired

    root = Path(__file__).parents[1]/"evaluations/learning"
    grades = json.loads((root/"27-panel-v2.json").read_text())
    confirmation = json.loads((root/"30-slice-confirmation.json").read_text())
    for topic, data in confirmation["slices"].items():
        card = {k: v for k, v in decode(grades[data["model"]]).items() if not k.startswith("test/")}
        proposal = refine(card)[1][topic]
        assert proposal == data["proposal"]
        a, b = proposal["parent"], proposal["candidate"]
        for observed, comparison in (("panel", "comparison"), ("adjusted", "sensitivity")):
            left, right = data[observed][a], data[observed][b]
            assert len(left) == len(right) == 24
            assert paired(left, right) == data[comparison]
        assert data["comparison"]["lost"] > 0
        if topic == "ordinal":
            assert data["actual"][a] == {"verified": 17, "blocked_by_grader": 7}
            assert data["actual"][b] == {"verified": 19, "blocked_by_grader": 5}
