import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from car_agent.learning.evolution import EvolvingRepairs, Episode
from car_agent.learning.repairs import Fault, parse_draft, repair_space
from car_agent.task_planning import GoalPlan


def draft(consumer="navigation", field="destination", path="selected", source="local_life", cue="按坐标导航"):
    return {"tasks": [
        {"id": "source", "domain": source, "query": "搜索站前的咖啡店"},
        {"id": "target", "domain": consumer, "query": cue, "depends_on": ["source"],
         "bind_slots": {field: "source." + path}},
    ]}


def feed(learner, cue="location", field="destination", source="local_life", *, session=None, ticket=None,
         edit=None):
    seq = learner.archive[-1].seq + 1 if learner.archive else 1
    fault = Fault("navigation", field, "selected", source, cue)
    token = learner.ticket(fault)
    learner.observe(Episode(seq, session or f"s{seq}", fault, edit or cue, token if ticket is None else ticket))


@pytest.mark.parametrize("source,key,path,consumer,cue,edit", [
    ("navigation", "route", "route", "planning", "保存路线", "details"),
    ("weather", "content", "result", "planning", "把天气存入行程", "details"),
    ("music", "result", "result", "planning", "保存歌曲检索结果", "details"),
    ("local_life", "poi_id", "selected.poi_id", "local_life", "查看详情", "id"),
    ("local_life", "destination", "selected.coordinates", "navigation", "按坐标导航", "location"),
    ("navigation", "anchor", "selected", "local_life", "用地名搜索餐厅", "name"),
])
def test_only_one_invalid_binding_is_rewritten_and_whole_goal_plan_is_verified(source, key, path, consumer, cue, edit):
    value = draft(consumer, key, path, source, cue)
    original = deepcopy(value)
    with pytest.raises(ValidationError):
        GoalPlan.model_validate(value)
    space = repair_space({"raw": SimpleNamespace(content=json.dumps(value)), "parsed": None,
                          "parsing_error": ValueError()})
    result = space.supported(edit)
    assert result is not None and space.match_retry(result) == edit
    assert result.tasks[1].query == cue and result.tasks[1].depends_on == ["source"]
    assert result.tasks[1].bind_slots == ({"details": f"source.{path}"} if edit == "details"
                                          else {key: "source.selected." + edit})
    assert value == original
    assert repair_space(result.model_dump()) is None
    result.tasks[0].query = "换一个任务"
    assert space.match_retry(result) is None


def test_no_automatic_repair_of_unknown_fields_writes_approval_or_multiple_errors():
    assert parse_draft('{"tasks":[],"tasks":[]}') is None
    assert parse_draft("{" * 50000) is None
    for value in [None, [], {"tasks": [1, 2]}, draft(field="secret"), draft(path="selected.url"),
                  draft(source="music"), draft("planning", "result", "result", "weather", "别保存"),
                  draft("planning", "reminder_id", "selected", "planning", "取消提醒"),
                  draft("planning", "result", "result", "music", "保存并取消提醒")]:
        assert repair_space(value) is None
    for update in [{"action": "save_itinerary"}, {"depends_on": []}, {"id": "source"},
                   {"bind_slots": {"destination": "source.selected", "origin": "source.selected"}}]:
        value = draft()
        value["tasks"][1].update(update)
        assert repair_space(value) is None
    for cue in ("去这里", "不要按坐标导航", "按地名和坐标导航"):
        space = repair_space(draft(cue=cue))
        assert space.supported("name") is space.supported("location") is None
    assert repair_space(draft()).supported("name") is None


def test_a_model_paraphrase_cannot_expand_the_scope_of_the_original_request():
    save = repair_space(draft("planning", "content", "result", "music", "保存歌曲到行程"))
    assert save.grounded("details", "搜歌然后把全部结果保存到行程")
    for request in ("搜歌然后不要保存", "搜歌，保存我选中的那首", "搜索歌曲", "搜歌保存第2项"):
        assert not save.grounded("details", request)
    coords = repair_space(draft())
    assert coords.grounded("location", "查附近商家，再按坐标导航")
    assert not coords.grounded("location", "查附近商家，再按店名导航")
    assert not coords.grounded("location", "查附近商家，再导航")


def test_a_sole_syntactic_alternative_is_not_evidence_of_user_intent():
    point = repair_space(draft(path="selected.coordinates"))
    assert point.grounded("location", "先找家咖啡店，再按经纬度导航")
    for request in ("搜咖啡店后按店名导航", "先搜店再导航", "用坐标还是名称都行"):
        assert not point.grounded("location", request)
    detail = repair_space(draft("local_life", "poi_id", "selected.poi_id", cue="查看商家详情"))
    assert detail.grounded("id", "找家咖啡店，看看我选的店的详情")
    assert not detail.grounded("id", "找附近的咖啡店，然后查天气")
    save = repair_space(draft("planning", "content", "result", "music", "保存全部检索结果"))
    assert save.grounded("details", "找几首歌，将完整的搜索结果保存到行程")
    for request in ("搜歌，把那首保存到行程", "把我点的歌存到行程", "搜几首歌，保存到行程",
                    "搜歌保存结果中的某一首", "请保存摘要", "查天气，保存天气完整结果"):
        assert not save.grounded("details", request)


def test_repair_cannot_enlarge_an_unrelated_goal_in_a_compound_request():
    weather = repair_space(draft("planning", "content", "result", "weather", "保存天气结果"))
    assert weather.grounded("details", "查杭州天气，然后将结果保存到行程")
    for request in ("查路线，保存完整路线", "看下天气，搜歌后保存所有歌曲",
                    "查气温，只保存最高温度", "只把天气的日期保存到行程"):
        assert not weather.grounded("details", request)


@pytest.mark.parametrize("source,path,goal,full,restricted", [
    ("weather", "result", "保存天气结果", "查杭州天气，把查询结果保存到行程",
     ("查杭州天气结果，保存最高气温到行程", "查天气预报，然后保存备注",
      "看下天气结果，把降雨量存到行程", "查询天气，保存结果但去掉日期",
      "查天气，保存完整结果到行程，另外存入一条备忘",
      "查天气，帮我解释“保存天气结果到行程”这句话")),
    ("navigation", "route", "保存路线结果", "规划路线，把这份路线结果存入行程",
     ("规划完整路线，保存公里数到行程", "查路线结果，把路费保存到行程",
      "查完整路线，保存路线的耗时", "规划路线，把路线结果保存到行程时去掉地址")),
    ("music", "result", "保存歌曲检索结果", "搜歌后将全部结果保存到行程",
     ("先展示全部歌曲，把喜欢的保存到行程", "搜索全部歌曲，保存前三首",
      "搜歌后保存全部结果的歌名", "搜歌，显示完整列表后存入最新的歌")),
    ("local_life", "result", "保存全部商家", "查附近咖啡店，保存全部商家到行程",
     ("找附近的咖啡店，列出全部商家，保存最便宜的", "查附近的全部商家，把地址存到行程",
      "查商家，保存全部结果里的高分店", "给我附近的完整列表，保存两家"))
])
def test_receipt_words_must_describe_the_object_of_the_save(source, path, goal, full, restricted):
    space = repair_space(draft("planning", "content", path, source, goal))
    assert space.grounded("details", full)
    for request in restricted:
        assert not space.grounded("details", request), request


@pytest.mark.parametrize("field,consumer,positive,other_task", [
    ("destination", "navigation", "查附近商场，然后按坐标导航到选中的商场",
     "按坐标找附近商场，然后导航到选中的商场"),
    ("origin", "navigation", "先找商场，再按坐标从选中的地点去火车站",
     "查商场坐标，然后从商场去火车站"),
    ("anchor", "local_life", "查公园，然后按坐标查选中地点附近的餐厅",
     "按坐标找公园，然后到公园附近查餐厅")
])
def test_a_coordinate_requested_for_another_goal_cannot_authorize_this_binding(
        field, consumer, positive, other_task):
    space = repair_space(draft(consumer, field))
    assert space.grounded("location", positive)
    assert not space.grounded("location", other_task)
    assert not space.grounded("location", positive.replace("按坐标", "别按坐标"))


def test_rejection_refines_a_rule_and_changes_the_next_search_strategy():
    learner, fixed = EvolvingRepairs(), EvolvingRepairs(adaptive=False)
    for agent in (learner, fixed):
        feed(agent)
        feed(agent)
        assert next(iter(agent.trials.values())).rule.guard == "shape"
        feed(agent, cue="name")
        assert agent.changes[-2]["event"] == "rejected"
        assert next(iter(agent.trials.values())).rule.guard == "cue"
        assert next(iter(agent.trials.values())).wins == 0 and not agent.skills
        feed(agent, source="navigation")
        feed(agent)
        assert agent.version == 5 and agent.skills[0][1].cue == "location"
        feed(agent, field="origin")
        feed(agent, field="origin")
    assert learner.credit["cue"] > learner.credit["shape"]
    assert next(iter(learner.trials.values())).rule.guard == "cue"
    assert next(iter(fixed.trials.values())).rule.guard == "shape"
    assert next(iter(learner.trials.values())).ticket != next(iter(fixed.trials.values())).ticket
    for agent in (learner, fixed):
        feed(agent, "name", field="origin")
        feed(agent, field="origin", source="navigation")
        feed(agent, field="origin")
        assert agent.version == 10
        assert agent.changes[-1]["parent"] == 5
        assert len(agent.skills) == 2
        assert len({s[1].shape for s in agent.skills}) == 2
    assert sum(c["event"] == "rejected" for c in fixed.changes) == 2
    assert sum(c["event"] == "rejected" for c in learner.changes) == 1


def test_a_new_independent_retry_is_required_for_every_shadow_win_and_replay_withdraws_children():
    agent = EvolvingRepairs()
    for s in ("a", "a", "a"):
        feed(agent, session=s)
    assert not agent.trials
    feed(agent, session="b")
    feed(agent, session="c", ticket="old")
    feed(agent, session="a")
    assert next(iter(agent.trials.values())).wins == 0
    feed(agent, session="c")
    assert next(iter(agent.trials.values())).wins == 0
    feed(agent, session="e")
    assert next(iter(agent.trials.values())).wins == 1
    feed(agent, session="d")
    assert agent.version == 9
    # Withdrawing one of the teaching sessions invalidates all proofs bound to the old lineage.
    rebuilt = EvolvingRepairs()
    for observation in agent.archive:
        if observation.session != "b":
            rebuilt.observe(observation)
    assert rebuilt.version == 0


def test_retry_after_exposure_to_another_fault_only_counts_as_negative_evidence():
    agent = EvolvingRepairs()
    feed(agent)
    feed(agent)
    feed(agent, field="origin", session="other-fault")
    feed(agent, session="other-fault")
    trial = next(iter(agent.trials.values()))
    assert trial.wins == trial.probes == 0
    assert not any(agent.credit.values())
    feed(agent, session="other-fault", cue="name")
    rejected, proposed = agent.changes[-2:]
    assert rejected["event"] == "rejected" and rejected["reason"] == "counterexample"
    assert proposed["guard"] == "cue" and proposed["event"] == "proposed"
    assert not agent.skills and next(iter(agent.trials.values())).wins == 0


def test_negative_feedback_retires_the_responsible_skill_and_descendants_with_higher_threshold():
    agent = EvolvingRepairs()
    for field in ["destination"] * 4 + ["origin"] * 4:
        feed(agent, field=field)
    assert len(agent.skills) == 2
    assert not agent.retire(9, 777, "manual")
    assert agent.retire(9, 4, "bad_case")
    assert not agent.skills and agent.changes[-2]["reason"] == "dependent_version"
    assert agent.changes[-1]["reason"] == "bad_case"
    assert all(credit <= 12 for credit in agent.credit.values())
    for _ in range(3):
        feed(agent)
    assert not agent.trials
    feed(agent)
    assert next(iter(agent.trials.values())).support == 3


def test_a_scarce_fault_cannot_starve_other_repair_families():
    agent = EvolvingRepairs()
    feed(agent)
    feed(agent)
    first = next(iter(agent.trials.values()))
    for _ in range(4):
        feed(agent, field="origin")
    assert agent.version == 6 and agent.skills[0][1].shape.startswith("navigation.origin ")
    assert first.probes == first.wins == 0
    feed(agent)
    feed(agent)
    assert agent.version == 8 and len(agent.skills) == 2 and not agent.trials


def receipt(agent, field, *, edit="details", source="weather", session=None, ticket=None):
    number = len(agent.archive) + 1
    fault = Fault("planning", field, "result", source, "unspecified")
    agent.observe(Episode(number, session or f"wave-{number}", fault, edit,
                          agent.ticket(fault) if ticket is None else ticket))
    return fault


def test_alias_transfer_proposes_an_unseen_spelling_but_never_skips_independent_validation():
    agent = EvolvingRepairs()
    for name in ["content"] * 4 + ["weather_result"] * 4:
        receipt(agent, name)
    target = Fault("planning", "result", "result", "weather", "unspecified")
    assert agent.lookup(target) is None and agent.ticket(target)
    assert agent.summary()["trials"][0]["parents"] == [4, 8]
    receipt(agent, "result", session="wave-1")
    receipt(agent, "result", ticket="")
    assert not agent.trials[target.shape].wins
    receipt(agent, "result")
    assert not agent.lookup(target)
    receipt(agent, "result")
    assert agent.lookup(target)[0] == 12
    assert agent.summary()["changes"][0]["parents"] == [4, 8]
    for source in ("music", "local_life"):
        assert not agent.lookup(Fault("planning", "result", "result", source, "unspecified"))
    assert agent.retire(13, 4, "bad_case")
    assert not agent.skills and not agent.trials


def test_transfer_is_withdrawn_on_counterevidence_and_never_combines_unrelated_receipts():
    for source, contrary in [("music", False), ("weather", True)]:
        agent = EvolvingRepairs()
        for _ in range(4):
            receipt(agent, "content", source=source)
        if contrary:
            receipt(agent, "result", edit="defer")
        for _ in range(4):
            receipt(agent, "weather_result")
        assert len(agent.skills) == 2 and not agent.trials
    agent = EvolvingRepairs()
    for name in ["content"] * 4 + ["weather_result"] * 4:
        receipt(agent, name)
    target = receipt(agent, "result", edit="defer")
    assert not agent.trials and not agent.lookup(target)
    assert agent.changes[-1]["reason"] == "counterexample"
    assert len(agent.skills) == 2


def test_transfer_ablation_with_identical_teachers_keeps_literal_matching():
    for active in (True, False):
        agent = EvolvingRepairs(transfer=active)
        for field in ["content"] * 4 + ["weather_result"] * 4 + ["result"] * 2:
            target = receipt(agent, field)
        assert bool(agent.lookup(target)) == active
        assert len(agent.skills) == (3 if active else 2)


def test_shared_receipt_conditions_preserve_exact_membership_guards_and_individual_rollback():
    shared, single = EvolvingRepairs(), EvolvingRepairs(pack=False)
    for name in ["content"] * 4 + ["weather_result"] * 4 + ["result"] * 2:
        for agent in (shared, single):
            receipt(agent, name)
        assert shared.skills == single.skills
        for field in ("content", "weather_result", "result", "route", "unseen"):
            for source in ("weather", "music"):
                fault = Fault("planning", field, "result", source, "unspecified")
                assert shared.lookup(fault) == single.lookup(fault)
    assert [version for version, _ in shared.skills] == [4, 8, 10]
    assert shared.summary()["programs"] == 2  # The derived source_cue stays separate.
    assert single.summary()["programs"] == 3
    assert shared.retire(11, 8, "manual")
    assert shared.summary()["programs"] == 1
    assert [version for version, _ in shared.skills] == [4]
    assert shared.lookup(Fault("planning", "weather_result", "result", "weather", "unspecified")) is None
    assert shared.lookup(Fault("planning", "result", "result", "weather", "unspecified")) is None


def test_full_condition_table_can_only_accept_new_exact_members_of_existing_groups():
    agent = EvolvingRepairs(transfer=False, program_limit=1)
    for name in ["content"] * 4 + ["weather_result"] * 4 + ["result"] * 4:
        receipt(agent, name)
    assert len(agent.skills) == 3 and agent.summary()["programs"] == 1
    for _ in range(4):
        feed(agent)
    assert not agent.trials and len(agent.skills) == 3
    assert agent.retire(17, 4, "manual")
    assert not agent.programs


def test_conflicting_retry_and_timeouts_never_promote_a_general_rule():
    agent = EvolvingRepairs()
    for _ in range(4):
        feed(agent)
    feed(agent, "name")
    assert not agent.skills and agent.changes[-1]["event"] == "retired"
    other = EvolvingRepairs()
    feed(other)
    feed(other)
    feed(other, cue="name")
    for _ in range(12):
        feed(other, cue="name")
    assert any(e.get("reason") == "insufficient_transfer" for e in other.changes)
    assert not other.skills
    with pytest.raises(ValueError):
        other.observe(other.archive[0])
    with pytest.raises(ValueError):
        feed(other, edit="create_reminder")
