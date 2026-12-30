from car_agent.learning.archive import Lesson, Request, Snapshot, clean, conflicts, induce


def test_structured_plan_is_grounded_in_the_predicted_source_and_extent():
    request = Request("ir", "不要前者，只存后者第二条")
    choice = Snapshot().predict(request)
    assert choice.target == "r2"
    plan = request.plan(choice.target)
    assert [t.id for t in plan.tasks] == ["i", "r", "copy"]
    assert plan.tasks[2].depends_on == ["r"]
    assert plan.tasks[2].bind_slots == {"details": "r.result.items.1"}
    assert "不要前者" in plan.tasks[2].query


def test_contrast_learns_an_unrecognized_scope_from_success_plus_failure():
    a = Lesson(Request("ri", "提醒保留第一条"), "r1", frozenset(), 0)
    b = Lesson(Request("ri", "提醒保留尾号"), "r2", frozenset({1}), 0)
    request = Request("ir", "行程保留尾号")
    assert not Snapshot().predict(request).target
    assert not Snapshot("contrast", (b,)).predict(request).target
    assert Snapshot("contrast", (a, b)).predict(request).target == "i2"
    different = Lesson(Request("ir", "行程保留尾号"), "i2", frozenset(), 0)
    assert not any(induce((a, different)))


def test_conflict_masks_all_methods_and_keeps_reference_order_scoped():
    a = Lesson(Request("ri", "留前者第一项"), "r1", frozenset(), 0)
    b = Lesson(Request("ri", "留前者 第一项。"), "i1", frozenset(), 1)
    other = Request("ir", a.request.text)
    blocked = conflicts([a, b])
    for rule in ("hand", "near", "contrast", "joint", "all"):
        assert not Snapshot(rule, (a, b), blocked).predict(a.request).target
    assert Snapshot("hand", (), blocked).predict(other).target == "i1"
    assert clean(a.request) != clean(other)
