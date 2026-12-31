import pytest

from car_agent.learning.archive import Request, Snapshot
from car_agent.learning.archive_search import Feedback, Search, protected_losses


def exercise(search, n):
    pairs = [(Request("ri", f"{n}提醒第{k}条"), Request("ri", f"{n}行程第{k}条")) for k in (1, 2)]
    selected = search.choose(pairs)
    answers = {q: source + str(i) for i, pair in enumerate(pairs, 1) for q, source in zip(pair, "ri")}
    search.teach([Feedback(q, answers[q], True) for pair in selected for q in pair])


def evaluator(n, reject=False):
    def check(policy):
        return {(n, "check", i): i != 0 or policy.rule == "contrast" for i in range(6)}
    def audit(policy):
        return {(n, "audit", i): not (reject and policy.rule == "contrast" and i == 2) for i in range(4)}
    return check, audit


def test_independent_regression_restores_parent_and_changes_next_proposal_set():
    learner = Search()
    exercise(learner, 1)
    parent = learner.current
    learner.review(*evaluator(1, reject=True))
    assert learner.trace[-1]["rolled_back"] and learner.current is parent
    assert learner.priority["contrast"] == -2
    exercise(learner, 2)
    assert "contrast" not in learner.proposals
    blind = Search(meta=False)
    exercise(blind, 1)
    blind.review(*evaluator(1, reject=True))
    exercise(blind, 2)
    assert "contrast" in blind.proposals


def test_no_label_without_selection_and_no_update_on_missing_or_reused_validation():
    learner = Search()
    exercise(learner, 0)
    with pytest.raises(ValueError):
        learner.review(*evaluator(0)[:1], lambda _: {})
    assert not learner.trace and not any(learner.priority.values())
    learner.review(*evaluator(0))
    assert learner.current.rule == "contrast"
    exercise(learner, 1)
    with pytest.raises(ValueError):
        learner.review(*evaluator(0))
    with pytest.raises(ValueError):
        learner.freeze()


def test_contradiction_withdraws_version_and_does_not_teach_conflict():
    learner = Search()
    exercise(learner, 0)
    learner.review(*evaluator(0))
    previous = learner.current
    old = previous.bank[0]
    pool = [(Request("ri", old.request.text + "。"), Request("ri", "额外请求")),
            (Request("ir", "另外一条"), Request("ir", "另一组"))]
    chosen = learner.choose(pool)
    labels = [Feedback(q, "i2", False) for p in chosen for q in p]
    with pytest.raises(ValueError):
        learner.teach(labels)
    assert learner.current == previous and len(learner.lessons) == 4
    learner.teach([Feedback(f.request, "i2", True) for f in labels])
    assert learner.withdrawn == 1 and learner.current.rule == "hand"
    assert learner.current.predict(old.request).target is None
    assert not any(r.request == old.request for r in learner.usable)
    assert protected_losses(previous, Snapshot("all", ()), previous.bank) > 0
