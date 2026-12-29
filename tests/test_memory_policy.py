import pytest

from evaluations.memory_policy import Learner, cases


def marks(split, index, successes=()):
    return {case.key: i in successes for i, case in enumerate(cases(split, index))}


def test_feedback_controls_order_without_mutating_snapshots():
    learner = Learner()
    for n in range(3):
        learner.teach(marks("teach", n, range(1, 12)))
        a, b = learner.proposals
        if n == 0:
            assert (a, b) == ("nearest", "pair")
            assert len(learner.proposals[b].bank) == 2
        elif n == 1:
            assert (a, b) == ("nearest", "diverse")
            assert len(learner.proposals[b].retrieve("歌曲")) == 2
        learner.validate({"current": marks("check", n, [0]),
                          a: marks("check", n, [0, 1] if n == 0 else [0]),
                          b: marks("check", n, [1, 2])})
    policies = learner.freeze()
    assert len(policies["validated"].bank) == 2
    assert len(policies["unchecked"].bank) == 6
    assert len(policies["all"].bank) == 36
    assert learner.history[0]["priority"]["pair"] == -1
    assert Learner().current.bank == ()


def test_no_unchecked_promotion_or_label_leaks():
    learner = Learner()
    with pytest.raises(ValueError):
        learner.teach(marks("check", 0))
    learner.teach(marks("teach", 0, range(12)))
    assert learner.proposals["nearest"].messages("新题") == learner.current.messages("新题")
    with pytest.raises(ValueError):
        learner.validate({"current": marks("check", 0)})
    with pytest.raises(ValueError):
        learner.freeze()
