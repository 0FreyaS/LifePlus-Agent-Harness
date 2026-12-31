from copy import deepcopy
import pytest

from evaluations.panel_policy import ARMS
from evaluations.panel_report import decode, encode, policies, summarize


def all_pass():
    return [{arm: "P"*20 for arm in (["base"] if i < 2 else ARMS)} for i in range(20)]


def test_unknown_is_separate_and_partial_pairs_are_excluded():
    panel = all_pass()
    panel[-1]["check"] = "UX" + "P"*17 + "-"
    stats = summarize(panel)
    assert stats["total"]["pairs"] == 59 and stats["skipped_pairs"] == 1
    check = stats["total"]["methods"]["check"]
    assert (check["gained"], check["lost"], check["unknown"]) == (2, 0, 1)
    assert (check["known_gains"], check["jointly_known"]) == (1, 117)
    assert check["distinct"] == 118 and check["gained_pairs"] == 1
    assert encode(decode(panel)) == panel


def test_no_test_scores_can_affect_selection_and_no_training_gaps():
    a = all_pass()
    b = deepcopy(a)
    for turn in b[14:]:
        turn["base"] = "B"*20
    assert policies(decode(a)) == policies(decode(b))
    b[6]["joint"] = "-"*20
    with pytest.raises(ValueError):
        decode(b)
