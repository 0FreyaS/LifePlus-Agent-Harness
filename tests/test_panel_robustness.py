from evaluations.panel_cases import tasks
from evaluations.panel_policy import ARMS
from evaluations.panel_report import summarize
from evaluations.panel_robustness import rename, sensitivity, swap_query


def test_intervention_preserves_edges_and_only_changes_one_demand():
    for i in range(14, 20):
        batch = list(tasks(i))
        for j, case in enumerate(batch):
            plan = rename(case.gold)
            assert case.grade(plan.model_dump_json()) == "pass"
            changed = swap_query(plan, case, batch[j ^ 1])
            assert case.grade(changed.model_dump_json()) == "semantic"
            assert sum(a.query != b.query for a, b in zip(changed.tasks, plan.tasks)) == 1
            assert [t.bind_slots for t in changed.tasks] == [t.bind_slots for t in plan.tasks]


def test_all_24_orders_preserve_labels_and_include_declared_order():
    card = [{a: ("PP" if a != "base" else "PB")*10 for a in (["base"] if i < 2 else ARMS)}
            for i in range(20)]
    stats = sensitivity(card)
    assert len({t["order"] for t in stats["orders"]}) == 24 and stats["items"] == 120
    original = summarize(card)
    for name, view in stats["orders"][0]["scores"].items():
        assert view["passed"] == original["total"]["methods"][name]["passed"]
        assert stats["orders"][0]["routes"][name] == original["policies"][name]["policy"]
