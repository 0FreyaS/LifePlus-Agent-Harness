from dataclasses import replace
from itertools import permutations

from car_agent.learning.audits import AuditBook
from car_agent.learning.repairs import Fault


def test_rechecks_are_specific_to_version_source_and_cue_even_for_broad_rules():
    book = AuditBook()
    original = Fault("planning", "content", "result", "weather", "unspecified")
    other = replace(original, source="music")
    for seq, fault in enumerate([original, other, original], 5):
        book.require(4, seq, fault)
    book.require(8, 9, original)
    assert book.summary([4]) == [dict(version=4, unresolved=3, contexts=2)]
    ticket = book.issue(4, original)
    assert ticket == (5, 7)
    assert book.settle(4, other, ticket) == book.settle(8, original, ticket) == 0
    assert book.settle(4, replace(original, cue="name"), ticket) == 0
    assert book.settle(4, original, [True, 5]) == 0
    assert book.settle(4, original, ticket) == 2
    assert book.settle(4, original, ticket) == 0
    assert book.summary([4]) == [dict(version=4, unresolved=1, contexts=1)]
    assert book.summary([8]) == [dict(version=8, unresolved=1, contexts=1)]


def test_out_of_order_gaps_survive_an_older_review_even_if_their_sequence_is_lower():
    fault = Fault("planning", "content", "result", "weather", "unspecified")
    for order in permutations([5, 6, 7, 8]):
        at_issue, at_settlement = AuditBook(), AuditBook()
        for i in order[:2]:
            at_issue.require(4, i, fault)
        frozen = at_issue.issue(4, fault)
        for i in sorted(order):
            at_settlement.require(4, i, fault)
        assert at_settlement.settle(4, fault, frozen) == 2
        assert set(at_settlement.issue(4, fault)) == set(order[2:])
