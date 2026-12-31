"""Real coordinator, queue, approval and verifier with controlled model/tool transport."""
import asyncio
import json

import httpx
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from pydantic import ValidationError

from car_agent.api.app import app, settings
from car_agent.learning.planner import PlannerLearning
from car_agent.task_planning import GoalPlan

STATE = "/api/learning/planner/state"
ROLLBACK = "/api/learning/planner/rollback"


class Transport:
    def __init__(self):
        self.attempts, self.writes = 0, 0
        self.valid_first = self.different = self.fail_write = self.bad_both = False
        self.contradiction = False
        self.invalid_key = "content"
        self.city = "杭州"
        self.messages = []

    def with_structured_output(self, schema, **kwargs):
        model = self

        class Call:
            async def ainvoke(self, messages):
                model.messages.extend(messages)
                if schema is GoalPlan:
                    model.attempts += 1
                    retry = len(messages) > 2
                    key = "details" if model.valid_first or (retry and not model.bad_both) else model.invalid_key
                    draft = {"tasks": [
                        {"id": "w", "query": "查" + model.city + "天气", "domain": "weather"},
                        {"id": "s", "query": "保存天气结果到行程", "domain": "planning",
                         "depends_on": ["w"], "bind_slots": {key: "w.result"}}]}
                    if retry and model.different:
                        draft["tasks"][0]["query"] += "，改查明天"
                    if retry and model.contradiction:
                        draft["tasks"][1]["bind_slots"]["details"] = "w.slots"
                    raw = AIMessage(content=json.dumps(draft))
                    try:
                        return {"raw": raw, "parsed": schema.model_validate(draft), "parsing_error": None}
                    except ValidationError as exc:
                        return {"raw": raw, "parsed": None, "parsing_error": exc}
                if schema.__name__ == "WeatherExecutionDecision":
                    return {"action": "weather_lookup", "tool_name": "maps_weather", "slots": {"city": model.city}}
                assert schema.__name__ == "PlanningExecutionDecision"
                return {"action": "save_itinerary", "tool_name": "save_itinerary",
                        "slots": {"title": "天气记录", "details": {"city": "未验证"}}}
        return Call()

    async def astream(self, messages):
        yield AIMessageChunk(content="天气已查询。")

    async def dispatch(self, name, arguments, task_id):
        if name == "maps_weather":
            return {"ok": True, "city": self.city, "date": arguments["forecast_date"],
                    "day_weather": "雨", "low": 10, "high": 20}
        assert name == "save_itinerary"
        self.writes += 1
        if self.fail_write:
            return {"ok": False, "error": "服务不可用", "retryable": False}
        from car_agent.tools import LifeTools
        return await LifeTools(settings.database_path).call(name, arguments)


@pytest.fixture
async def harness(tmp_path, monkeypatch):
    for name, value in dict(app_mode="local", database_path=str(tmp_path / "planner.sqlite3"),
                            chroma_path=str(tmp_path / "chroma"), langfuse_enabled=False,
                            input_event_provider="llm", domain_route_provider="llm", planning_gate_provider="rules",
                            model_api_key=None, mysql_dsn=None, redis_url=None, checkpoint_postgres_dsn=None).items():
        monkeypatch.setattr(settings, name, value)
    transport = Transport()
    async with app.router.lifespan_context(app):
        app.state.context.llm = transport
        app.state.context.tool_queue.dispatcher = transport.dispatch
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers={"X-Demo-User": "tester"}) as client:
            yield client, transport


async def wait(client, task_id, target=("waiting_user",)):
    for _ in range(260):
        task = (await client.get("/api/tasks/" + task_id)).json()
        if task["status"] in target:
            return task
        if task["status"] in ("failed", "partial", "cancelled", "interrupted"):
            raise AssertionError((task["status"], task.get("answer")))
        await asyncio.sleep(.02)
    raise AssertionError(task["status"])


async def request(harness, *, status="waiting_user", sid=None, message=None):
    client, transport = harness
    sid = sid or (await client.post("/api/sessions")).json()["id"]
    result = await client.post(f"/api/sessions/{sid}/messages", json={
        "message": message or "查" + transport.city + "天气，然后保存结果到行程", "mode": "live"})
    assert result.status_code == 200
    return await wait(client, result.json()["task_id"], (status,))


async def confirm(harness, group, *, action="approve", target=("completed",)):
    client, transport = harness
    child = next(c for c in group["children"] if c["domain"] == "planning")
    card = child["interrupt"]
    assert card["kind"] == "approval" and card["arguments"]["details"]["city"] == transport.city
    response = await client.post(f"/api/tasks/{child['id']}/resume",
                                 json={"interrupt_id": card["id"], "action": action, "value": {}})
    assert response.status_code == 200
    return await wait(client, group["id"], target)


async def state(client):
    response = await client.get(STATE)
    assert response.status_code == 200, response.text
    return response.json()


async def enable(client, mode="shadow"):
    res = await client.put(STATE, json={"state": mode})
    assert res.status_code == 200 and res.json()["state"] == mode


async def learn(harness):
    client, transport = harness
    await enable(client)
    groups = []
    for index, city in enumerate(["杭州", "沈阳", "昆明", "天津"]):
        transport.city = city
        group = await request(harness)
        groups.append(group)
        before = await state(client)
        assert before["verified_pairs"] == index and before["pending"] == 1
        assert transport.writes == index
        await confirm(harness, group)
    learned = await state(client)
    assert learned["verified_pairs"] == 4 and learned["version"] == 4
    assert learned["skills"][0]["edit"] == "details"
    assert learned["changes"][0]["wins"] == 2
    return groups


async def test_recovery_replaces_one_retry_only_after_evidence_and_keeps_user_approval(harness):
    client, transport = harness
    await learn(harness)
    assert transport.attempts == 8
    await enable(client, "assist")
    transport.city = "大理"
    group = await request(harness)
    assert transport.attempts == 9 and transport.writes == 4
    completed = await confirm(harness, group)
    assert transport.writes == 5 and completed["status"] == "completed"
    report = await state(client)
    assert report["verified_pairs"] == 4  # never train on our own edit
    assert report["applied"] == report["verified_applications"] == 1
    assert not report["recent"][0]["comparison"]
    trace = (await client.get(f"/api/tasks/{group['id']}/trace")).json()
    assert sum(item["type"] == "learning.planner.repaired" for item in trace) == 1
    assert next(item for item in trace if item["type"] == "model.structured.invalid")["will_retry"] is False
    assert not any("ticket" in m["content"] or "learning.planner" in m["content"] for m in transport.messages)
    stored = await app.state.db.fetchall("SELECT data_json FROM planner_lessons")
    for secret in ("杭州", "沈阳", "大理", "天气", "查询", "任务", "行程"):
        assert secret not in str(stored) and secret not in str(report)
    await client.put(f"/api/tasks/{group['id']}/review", json={"is_bad_case": True})
    rolled = await state(client)
    assert not rolled["skills"] and rolled["changes"][0]["reason"] == "bad_case"
    await request(harness)
    assert transport.attempts == 11


async def test_a_broader_model_paraphrase_can_neither_apply_a_rule_nor_teach_it(harness):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    # Both controlled drafts say "save the weather result", but the actual
    # request narrows the save to one field. Keep the normal retry and approval.
    group = await request(harness, message="查询天津天气结果，然后保存最高气温到行程")
    assert transport.attempts == 10 and transport.writes == 4
    report = await state(client)
    assert report["pending"] == report["applied"] == 0
    assert report["verified_pairs"] == 4
    await confirm(harness, group, action="reject", target=("partial", "completed", "cancelled"))
    assert transport.writes == 4


async def test_shadow_scores_only_the_prediction_made_before_an_unseen_verified_retry(harness):
    client, transport = harness
    groups = await learn(harness)
    empty = {"agreed": 0, "conflicted": 0}
    assert (await state(client))["comparisons"] == {"shadow": empty, "audit": empty}
    forecast = await request(harness)
    assert transport.attempts == 10  # no substitution in observation mode
    assert (await state(client))["comparisons"]["shadow"] == empty
    await confirm(harness, forecast)
    report = await state(client)
    assert report["comparisons"]["shadow"] == {"agreed": 1, "conflicted": 0}
    assert report["recent"][0]["comparison"] == {
        "kind": "shadow", "version": 4, "edit": "details", "outcome": "agreed"}
    await confirm(harness, await request(harness, sid=forecast["session_id"]))
    assert (await state(client))["comparisons"] == report["comparisons"]
    # Withdrawing a training case also withdraws its counterfactual score.
    await client.put(f"/api/tasks/{groups[0]['id']}/review", json={"is_bad_case": True})
    after = await state(client)
    assert not after["skills"] and after["comparisons"]["shadow"] == empty


async def test_review_of_any_supporting_child_withdraws_its_effect_and_version_conflicts(harness):
    client, transport = harness
    groups = await learn(harness)
    await client.put(f"/api/tasks/{groups[1]['children'][0]['id']}/review", json={"is_bad_case": True})
    report = await state(client)
    assert report["verified_pairs"] == 3 and report["excluded"] == 1 and not report["skills"]
    assert (await client.post(ROLLBACK, json={"version": 4})).status_code == 409
    await client.put(f"/api/tasks/{groups[1]['children'][0]['id']}/review", json={"is_bad_case": False})
    assert (await state(client))["version"] == 4
    replies = await asyncio.gather(*(client.post(ROLLBACK, json={"version": 4}) for _ in range(2)))
    assert sorted(r.status_code for r in replies) == [200, 409]
    assert not (await state(client))["skills"]
    assert transport.attempts == 8


async def test_no_positive_label_from_rejected_write_unrelated_retry_or_valid_first_answer(harness):
    client, transport = harness
    assert (await state(client))["state"] == "off"
    await confirm(harness, await request(harness))
    await enable(client)
    await confirm(harness, await request(harness), action="reject", target=("partial", "completed", "cancelled"))
    transport.different = True
    await confirm(harness, await request(harness))
    transport.different = False
    transport.valid_first = True
    await confirm(harness, await request(harness))
    transport.valid_first = False
    transport.bad_both = True
    await request(harness, status="failed")
    assert (await state(client))["verified_pairs"] == 0
    assert transport.attempts == 9


async def test_learning_is_private_scoped_and_card_settings_do_not_grant_repair_consent(harness, monkeypatch):
    client, _ = harness
    await client.put("/api/learning/live", json={"enabled": True})
    assert (await state(client))["state"] == "off"
    for payload in ({"state": "on"}, {"state": "assist", "user_id": "other"}, {"state": 1}):
        assert (await client.put(STATE, json=payload)).status_code == 422
    await enable(client)
    await confirm(harness, await request(harness))
    other = {"X-Demo-User": "other"}
    assert (await client.get(STATE, headers=other)).json()["verified_pairs"] == 0
    await client.delete(STATE, headers=other)
    monkeypatch.setattr(settings, "planner_model_name", "different")
    assert (await PlannerLearning(app.state.db, settings).summary("tester"))["state"] == "off"
    assert (await state(client))["verified_pairs"] == 1
    cleared = (await client.delete(STATE)).json()
    assert cleared["state"] == "off" and not cleared["recent"]
    assert not await app.state.db.fetchone("SELECT * FROM planner_lessons")
    assert (await client.get("/api/learning/live")).json()["enabled"]


async def test_a_pending_approval_cannot_create_experience_across_a_consent_change(harness):
    client, _ = harness
    await enable(client)
    task = await request(harness)
    assert (await state(client))["pending"] == 1
    await enable(client, "off")
    await enable(client, "assist")
    await confirm(harness, task)
    assert not (await state(client))["recent"]


async def test_replay_is_an_isolated_explanation_and_never_imports_samples(harness):
    client, transport = harness
    before = await state(client)
    result = (await client.get("/api/learning/planner/replay")).json()
    assert result["scope"] == "synthetic_binding_replay" and result["model_calls"] == 0
    assert result["methods"]["adaptive_search"]["skills"] > 1
    assert await state(client) == before and transport.attempts == transport.writes == 0


async def test_assist_periodically_withholds_a_skill_and_retires_it_on_independent_contradiction(harness):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    for _ in range(4):
        await confirm(harness, await request(harness))
    before = await state(client)
    assert before["due"] == [4] and before["verified_pairs"] == 4
    assert transport.attempts == 8 + 4
    transport.contradiction = True
    task = await request(harness)
    assert transport.attempts == 14 and transport.writes == 8
    await confirm(harness, task)
    after = await state(client)
    assert after["verified_pairs"] == 4 and after["counterexamples"] == 1
    assert after["comparisons"]["audit"] == {"agreed": 0, "conflicted": 1}
    assert after["recent"][0]["comparison"]["outcome"] == "conflicted"
    assert not after["skills"] and after["changes"][0]["reason"] == "counterexample"
    assert not after["due"]


async def test_repeat_sessions_cannot_discharge_a_due_audit(harness):
    client, _ = harness
    groups = await learn(harness)
    await enable(client, "assist")
    assisted = []
    for _ in range(4):
        group = await request(harness)
        assisted.append(group)
        await confirm(harness, group)
    # Neither a teacher's session nor one exposed only to our own edit is fresh.
    for previous in (groups[0], assisted[-1]):
        await confirm(harness, await request(harness, sid=previous["session_id"]))
        report = await state(client)
        assert report["due"] == [4] and report["comparisons"]["audit"]["agreed"] == 0
    await confirm(harness, await request(harness))
    report = await state(client)
    assert report["due"] == [] and report["comparisons"]["audit"]["agreed"] == 1


async def test_a_session_exposed_to_assistance_cannot_validate_a_different_proposal(harness):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    exposed = await request(harness)
    await confirm(harness, exposed)
    transport.invalid_key = "weather_result"
    for _ in range(2):
        await confirm(harness, await request(harness))
    assert (await state(client))["trials"][0]["wins"] == 0
    await confirm(harness, await request(harness, sid=exposed["session_id"]))
    assert (await state(client))["trials"][0]["wins"] == 0
    for _ in range(2):
        await confirm(harness, await request(harness))
    assert len((await state(client))["skills"]) == 2


async def test_a_verified_alternative_binding_can_only_veto_a_candidate(harness):
    client, transport = harness
    await enable(client)
    for _ in range(2):
        await confirm(harness, await request(harness))
    assert (await state(client))["trials"]
    transport.contradiction = True
    for _ in range(4):
        await confirm(harness, await request(harness))
    report = await state(client)
    assert not report["skills"] and not report["trials"]
    assert report["verified_pairs"] == 2 and report["counterexamples"] == 4
    assert report["changes"][0]["reason"] == "counterexample"


async def test_two_verified_receivers_can_suggest_a_third_with_no_direct_use_before_validation(harness):
    client, transport = harness
    groups = await learn(harness)
    transport.invalid_key = "weather_result"
    for _ in range(4):
        await confirm(harness, await request(harness))
    active = await state(client)
    assert active["version"] == 8
    assert active["trials"][0]["parents"] == [4, 8]
    assert active["programs"] == 1 and active["program_limit"] == 8 and len(active["skills"]) == 2
    assert active["trials"][0]["wins"] == 0
    await enable(client, "assist")
    transport.invalid_key = "result"
    for _ in range(2):
        await confirm(harness, await request(harness))
    assert transport.attempts == 20
    verified = await state(client)
    assert verified["version"] == 10 and verified["changes"][0]["parents"] == [4, 8]
    assert verified["programs"] == 2 and len(verified["skills"]) == 3
    pending = await request(harness)
    assert transport.attempts == 21 and transport.writes == 10
    await confirm(harness, pending)
    await client.put(f"/api/tasks/{groups[0]['id']}/review", json={"is_bad_case": True})
    rebuilt = await state(client)
    assert not any(item["version"] == 10 for item in rebuilt["skills"])
    await request(harness)
    assert transport.attempts == 23


async def test_failed_learned_edit_is_retracted_and_store_failures_fall_back(harness, monkeypatch):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    transport.fail_write = True
    group = await request(harness)
    await confirm(harness, group, target=("failed", "partial"))
    report = await state(client)
    assert not report["version"] and report["changes"][0]["reason"] == "execution_failed"

    async def broken(*args):
        raise RuntimeError("failed learning projection")

    monkeypatch.setattr("car_agent.learning.planner._rebuild", broken)
    transport.fail_write = False
    await confirm(harness, await request(harness))
    assert transport.attempts == 11


class ArchiveTransport:
    """Only model interfaces are controlled. Bindings come from a frozen local policy."""
    def __init__(self, policy):
        self.policy = policy
        self.plans = []

    def with_structured_output(self, schema, **kwargs):
        from car_agent.learning.archive import Request, SOURCES
        by_query = {v: k for k, v in SOURCES.items()}
        transport = self

        class Call:
            async def ainvoke(self, messages, config=None):
                text = messages[-1]["content"]
                if schema is GoalPlan:
                    first, second, query = text.split("；")
                    prompt = Request(by_query[first] + by_query[second], query.removeprefix("新建副本："))
                    choice = transport.policy.predict(prompt)
                    plan = prompt.plan(choice.target)
                    transport.plans.append(plan)
                    return plan
                assert schema.__name__ == "PlanningExecutionDecision"
                query = json.loads(text)["query"]
                if query in by_query:
                    action = "list_reminders" if by_query[query] == "r" else "list_itineraries"
                    return {"action": action, "tool_name": action, "slots": {}}
                assert query.startswith("在行程中新建副本：")
                return {"action": "save_itinerary", "tool_name": "save_itinerary",
                        "slots": {"title": "独立复查", "details": {"intruder": True}}}
        return Call()

    async def astream(self, messages):
        yield AIMessageChunk(content="本地归档测试")


@pytest.mark.parametrize("study,position,approve", [
    ("archive", 6, True), ("archive", 4, False), ("boundary", 6, True), ("boundary", 12, True),
])
async def test_archive_policy_to_real_receipt_and_database(harness, tmp_path, study, position, approve):
    from car_agent.execution_verification import verify_execution
    from car_agent.learning.archive import SOURCES, Snapshot
    from car_agent.tools import LifeTools
    from evaluations.archive_study import corpus, flatten, learn, reference, source_states

    from evaluations.archive_boundary import challenge, CheckedSearch
    from car_agent.learning.archive_search import Search

    client, _ = harness
    parts, labels = challenge() if study == "boundary" else corpus()
    parts.pop("defer", None)
    hold = flatten(parts.pop("hold"))
    prompt = hold[position]
    assert Snapshot().predict(prompt).target is None
    training = {q: labels[q] for pairs in parts.values() for q in flatten(pairs)}
    training_states = await source_states(LifeTools(str(tmp_path / "teachers.db")), "teacher")
    trained, _ = learn(parts, training, training_states, 0, search=CheckedSearch if study == "boundary" else Search)
    transport = ArchiveTransport(trained.current)
    tools = LifeTools(settings.database_path)
    await source_states(tools, "tester")
    receipts = []

    async def dispatch(name, arguments, task_id):
        assert name in ("list_reminders", "list_itineraries", "save_itinerary")
        assert arguments["user_id"] == "tester"
        result = await tools.call(name, arguments)
        assert result["ok"] and not result.get("simulated")
        receipts.append((name, result))
        return result

    app.state.context.llm = transport
    app.state.context.tool_queue.dispatcher = dispatch
    message = "；".join([*(SOURCES[k] for k in prompt.order), "新建副本：" + prompt.text])
    group = await request(harness, message=message)
    assert len(transport.plans) == 1
    child = next(c for c in group["children"] if c.get("interrupt"))
    card = child["interrupt"]
    assert card["kind"] == "approval"
    assert not any(name == "save_itinerary" for name, _ in receipts)
    snapshots = {}
    for _ in range(100):
        rows = await app.state.db.fetchall("SELECT * FROM tasks WHERE parent_task_id=?", (group["id"],))
        if sum(row["status"] == "completed" for row in rows) == 2:
            break
        await asyncio.sleep(.02)
    for row in rows:
        spec = json.loads(row["plan_json"])
        if spec["id"] in ("i", "r"):
            state = (await app.state.graph.aget_state({"configurable": {"thread_id": row["thread_id"]}})).values
            assert verify_execution(state)["contract_valid"] and state["mode"] == "live"
            snapshots[spec["id"]] = state
    assert set(snapshots) == {"i", "r"}
    expected = reference(snapshots, labels[prompt])
    assert (card["arguments"]["details"] == expected) == approve
    assert "intruder" not in card["arguments"]["details"]
    response = await client.post(f"/api/tasks/{child['id']}/resume", json={
        "interrupt_id": card["id"], "action": "approve" if approve else "reject", "value": {}})
    assert response.status_code == 200
    await wait(client, group["id"], ("completed",) if approve else ("partial", "cancelled", "failed"))
    stored = await tools.call("list_itineraries", {"user_id": "tester"})
    audit = [row for row in stored["items"] if row["title"] == "独立复查"]
    writes = [v for name, v in receipts if name == "save_itinerary"]
    assert len(audit) == len(writes) == int(approve)
    if approve:
        assert writes[0]["status"] == "saved"
        assert audit[0]["id"] == writes[0]["item_id"]
        assert json.loads(audit[0]["details_json"]) == writes[0]["details"] == expected
        thread = next(row["thread_id"] for row in rows if row["id"] == child["id"])
        state = (await app.state.graph.aget_state({"configurable": {"thread_id": thread}})).values
        proof = verify_execution(state)
        assert proof["contract_valid"] and proof["positive_result"]
        assert state["slot_sources"]["details"] == "predecessor_receipt"
        from evaluations.memory_semantics import execution_grade
        plan = transport.plans[0]
        evidence = {**snapshots, "copy": state}
        assert execution_grade(plan, evidence) == "verified"
        assert execution_grade(plan, snapshots) == "unknown"
        assert execution_grade(plan, {**evidence, "copy": {**state, "mode": "demo"}}) == "simulated"
        forged = {**state, "operation_result": {**state["operation_result"], "details": {"intruder": True}}}
        assert execution_grade(plan, {**evidence, "copy": forged}) == "fail"
        assert execution_grade(plan, {**evidence, "copy": {**state, "user_id": "another"}}) == "fail"


async def test_narrow_retry_is_not_a_counterexample_to_an_ineligible_full_save(harness):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    before = await state(client)
    transport.contradiction = True
    task = await request(harness, message="查询天津天气结果，然后只保存最高气温到行程")
    assert transport.attempts == 10
    await confirm(harness, task)
    report = await state(client)
    assert report["version"] == before["version"]
    assert report["credit"] == before["credit"]
    assert report["counterexamples"] == 0
    assert report["recent"][0]["signal"] == "uncertain"
    assert report["recent"][0]["comparison"] is None


async def test_out_of_scope_feedback_cannot_consume_a_validation_ticket(harness):
    client, transport = harness
    await enable(client)
    for _ in range(2):
        await confirm(harness, await request(harness))
    before = await state(client)
    transport.contradiction = True
    await confirm(harness, await request(harness, message="查杭州天气，然后仅保存气温到行程"))
    after = await state(client)
    assert after["trials"] == before["trials"] and after["credit"] == before["credit"]
    assert after["excluded"] == 1 and after["verified_pairs"] == 2
    row = await app.state.db.fetchone("SELECT data_json FROM planner_lessons ORDER BY seq DESC LIMIT 1")
    lesson = json.loads(row["data_json"])
    assert lesson["outside_scope"] and not lesson["ticket"] and not lesson["forecast"]
    assert "气温" not in row["data_json"]
    transport.contradiction = False
    for _ in range(2):
        await confirm(harness, await request(harness))
    assert len((await state(client))["skills"]) == 1


async def test_tool_failure_withdraws_assistance_without_teaching_the_wrong_guard(harness):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    before = await state(client)
    transport.fail_write = True
    await confirm(harness, await request(harness), target=("failed", "partial"))
    report = await state(client)
    assert report["version"] == 0
    assert report["credit"] == before["credit"]
    assert report["changes"][0]["reason"] == "execution_failed"
    assert report["recent"][0]["signal"] == "tool_failure"
    assert report["recent"][0]["credit_delta"] == {}
    assert report["feedback"]["tool_failure"] == 1
    assert report["counterexamples"] == 0
    assert await state(client) == report


async def test_missing_applied_proof_forces_an_unaided_audit_without_penalty(harness):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    before = await state(client)
    group = await request(harness)
    await confirm(harness, group)
    task = next(c for c in group["children"] if c["domain"] == "planning")
    await app.state.db.execute("UPDATE events SET data_json='{}' WHERE type='result.verified' AND task_id=?",
                               (task["id"],))
    incomplete = await state(client)
    assert incomplete["due"] == [4] and incomplete["credit"] == before["credit"]
    assert incomplete["feedback"]["unverified"] == 1 and not incomplete["verified_applications"]
    assert incomplete["recent"][0]["state"] == "excluded"
    await confirm(harness, await request(harness, sid=group["session_id"]))
    assert (await state(client))["due"] == [4]
    await confirm(harness, await request(harness))
    projected = await state(client)
    assert projected["comparisons"]["audit"]["agreed"] == 1 and not projected["due"]
    assert transport.attempts == 13


async def test_rejected_approval_is_not_a_tool_or_planning_failure(harness):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    before = await state(client)
    await confirm(harness, await request(harness), action="reject", target=("partial", "completed", "cancelled"))
    after = await state(client)
    assert after["feedback"]["cancelled"] == 1 and after["recent"][0]["credit_delta"] == {}
    assert after["version"] == 4 and after["credit"] == before["credit"] and not after["due"]
    assert transport.writes == 4


async def test_credit_attribution_is_versioned_and_review_overrides_unknown_failures(harness):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    before = await state(client)
    transport.fail_write = True
    group = await request(harness)
    await confirm(harness, group, target=("failed", "partial"))
    await client.put(f"/api/tasks/{group['id']}/review", json={"is_bad_case": True})
    reviewed = await state(client)
    assert reviewed["recent"][0]["signal"] == "bad_case"
    assert reviewed["recent"][0]["credit_delta"] == {"shape": -3}
    await client.put(f"/api/tasks/{group['id']}/review", json={"is_bad_case": False})
    assert (await state(client))["credit"] == before["credit"]
    # Reconstruct a legacy row. Replaying an old study must not rewrite its priorities.
    row = await app.state.db.fetchone("SELECT data_json FROM planner_lessons WHERE task_id=?", (group["id"],))
    data = json.loads(row["data_json"])
    data.pop("feedback_version")
    await app.state.db.execute("UPDATE planner_lessons SET data_json=? WHERE task_id=?",
                               (json.dumps(data), group["id"]))
    legacy = await state(client)
    assert legacy["credit"]["shape"] == before["credit"]["shape"] - 3
    assert legacy["recent"][0]["credit_delta"] == {"shape": -3}


async def test_replayed_write_conflict_cannot_change_the_next_unrelated_guard(harness):
    """Actual tool/database, controlled weather result and a seeded idempotency conflict."""
    from car_agent.tools import LifeTools

    client, transport = harness
    tools = LifeTools(settings.database_path)
    conflict = False
    results = []

    async def dispatch(name, args, task_id):
        if name == "maps_weather":
            return await transport.dispatch(name, args, task_id)
        assert name == "save_itinerary" and args["user_id"] == "tester"
        if conflict:
            original = await tools.call(name, {**args, "title": "已有记录"})
            assert original["ok"]
        result = await tools.call(name, args)
        results.append(result)
        return result

    app.state.context.tool_queue.dispatcher = dispatch
    await enable(client)
    for city in ("成都", "苏州", "沈阳", "杭州"):
        transport.city = city
        await confirm(harness, await request(harness))
    assert (await state(client))["version"] == 4
    await enable(client, "assist")
    conflict = True
    failed = await request(harness)
    await confirm(harness, failed, target=("failed", "partial"))
    assert len(results) == 5 and results[-1]["error_code"] == "IDEMPOTENCY_CONFLICT"
    current = await state(client)
    assert current["recent"][0]["signal"] == "tool_failure" and not current["skills"]
    conflict = False
    transport.invalid_key = "weather_result"
    for _ in range(2):
        await confirm(harness, await request(harness))
    after = await state(client)
    assert after["trials"][0]["guard"] == "shape" and not after["skills"]
    before_replay = transport.attempts, len(results)

    # Same ordered inputs and receipts, changing only the credit policy in the disposable journal.
    row = await app.state.db.fetchone("SELECT data_json FROM planner_lessons WHERE task_id=?", (failed["id"],))
    data = json.loads(row["data_json"])
    data.pop("feedback_version")
    await app.state.db.execute("UPDATE planner_lessons SET data_json=? WHERE task_id=?",
                               (json.dumps(data), failed["id"]))
    previous = await state(client)
    assert not previous["skills"] and previous["trials"][0]["guard"] == "cue"
    assert previous["credit"]["shape"] == after["credit"]["shape"] - 3
    assert (transport.attempts, len(results)) == before_replay
    readback = await tools.call("list_itineraries", {"user_id": "tester"})
    assert len(readback["items"]) == 7 and sum(i["title"] == "已有记录" for i in readback["items"]) == 1


async def test_outside_scope_trace_is_not_a_training_candidate_and_can_be_cleared(harness):
    client, transport = harness
    await enable(client)
    transport.contradiction = True
    group = await request(harness, message="查杭州天气，然后只保存温度到行程")
    await confirm(harness, group)
    query = "SELECT type,data_json FROM events WHERE task_id=? AND type LIKE 'learning.planner.%'"
    rows = await app.state.db.fetchall(query, (group["id"],))
    assert len(rows) == 1 and rows[0]["type"] == "learning.planner.outside_scope"
    assert json.loads(rows[0]["data_json"]) == {"eligible": False}
    await client.delete(STATE, headers={"X-Demo-User": "other"})
    assert (await state(client))["feedback"]["uncertain"] == 1
    await client.delete(STATE)
    assert (await state(client))["feedback"] == {}
    assert json.loads((await app.state.db.fetchone(query, (group["id"],)))["data_json"]) == {"cleared": True}
    assert (await client.get(f"/api/tasks/{group['id']}")).json()["status"] == "completed"


async def test_a_success_flag_without_a_persisted_target_cannot_teach(harness):
    client, transport = harness
    await enable(client)
    original = transport.dispatch

    async def fake_success(name, arguments, task_id):
        if name == "save_itinerary":
            return {"ok": True, "status": "saved", "item_id": "unbacked-claim",
                    "title": arguments["title"], "details": arguments["details"]}
        return await original(name, arguments, task_id)

    app.state.context.tool_queue.dispatcher = fake_success
    group = await request(harness)
    done = await confirm(harness, group)
    summary = await state(client)
    assert done["status"] == "completed"
    assert summary["verified_pairs"] == 0
    assert summary["recent"][0]["signal"] == "unverified"
    assert "unbacked-claim" not in json.dumps(summary)


@pytest.mark.parametrize("change,signal", [
    ("receipt", "write_mismatch"), ("id", "write_mismatch"), ("row", "write_mismatch"),
    ("other_owner", "unverified"), ("missing_receipt", "unverified"), ("bare_reply", "verified_pair"),
])
async def test_learning_checks_the_approved_local_write_without_copying_payloads(harness, change, signal):
    client, transport = harness
    await enable(client)
    original = transport.dispatch

    async def dispatch(name, arguments, task_id):
        result = await original(name, arguments, task_id)
        if name == "save_itinerary":
            assert result["ok"]
            if change == "receipt":
                return {**result, "details": {"city": "错误回执"}}
            if change == "id":
                return {**result, "item_id": "incorrect-id"}
            if change == "row":
                await app.state.db.execute("UPDATE itinerary_items SET details_json='{}' WHERE id=?",
                                           (result["item_id"],))
            if change == "other_owner":
                await app.state.db.execute("UPDATE itinerary_items SET user_id='another' WHERE id=?",
                                           (result["item_id"],))
            if change == "missing_receipt":
                await app.state.db.execute("DELETE FROM tool_receipts WHERE user_id=? AND idempotency_key=?",
                                           ("tester", arguments["idempotency_key"]))
            if change == "bare_reply":
                return {"ok": True, "status": "saved", "item_id": result["item_id"]}
        return result

    app.state.context.tool_queue.dispatcher = dispatch
    task = await request(harness)
    await confirm(harness, task)
    outcome = await state(client)
    assert outcome["recent"][0]["signal"] == signal and outcome["verified_pairs"] == int(signal == "verified_pair")
    assert not outcome["trials"] and not outcome["skills"] and not outcome["counterexamples"]
    lesson = await app.state.db.fetchone("SELECT data_json FROM planner_lessons WHERE task_id=?", (task["id"],))
    assert json.loads(lesson["data_json"])["write_proof"] in {"matched", "mismatch", "missing"}
    assert all(x not in lesson["data_json"] for x in ["错误回执", "杭州", "item_id", "details_json", "incorrect-id"])
    assert transport.writes == 1 and await state(client) == outcome


async def test_an_applied_write_mismatch_retires_without_reward_or_repeating_the_write(harness):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    old = await state(client)
    original = transport.dispatch

    async def corrupted(name, args, task_id):
        result = await original(name, args, task_id)
        return {**result, "details": {"other": True}} if name == "save_itinerary" else result

    app.state.context.tool_queue.dispatcher = corrupted
    group = await request(harness)
    await confirm(harness, group)
    result = await state(client)
    assert not result["skills"] and result["verified_applications"] == 0
    assert result["recent"][0]["signal"] == result["changes"][0]["reason"] == "write_mismatch"
    assert result["credit"] == old["credit"] and result["verified_pairs"] == 4
    assert transport.writes == 5 and transport.attempts == 9


async def test_readback_failure_cannot_break_a_write_or_admit_it_as_proof(harness, monkeypatch):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")

    async def missing(*args):
        raise RuntimeError("storage unavailable")

    group = await request(harness)
    with monkeypatch.context() as context:
        context.setattr("car_agent.learning.planner.readback", missing)
        done = await confirm(harness, group)
    assert done["status"] == "completed" and transport.writes == 5
    report = await state(client)
    assert report["due"] == [4] and not report["verified_applications"]
    assert report["recent"][0]["signal"] == "unverified"
    await confirm(harness, await request(harness))
    assert transport.attempts == 11 and transport.writes == 6
    assert not (await state(client))["due"]


async def test_audit_issued_before_a_late_evidence_gap_cannot_clear_that_gap(harness, monkeypatch):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    inflight = [await request(harness) for _ in range(4)]
    assert (await state(client))["due"] == [4]
    audit = await request(harness)
    assert transport.attempts == 14
    await confirm(harness, audit)
    assert not (await state(client))["due"]
    for group in inflight[1:]:
        await confirm(harness, group)

    async def unavailable(*_):
        return "missing"

    with monkeypatch.context() as context:
        context.setattr("car_agent.learning.planner.readback", unavailable)
        await confirm(harness, inflight[0])
    late = await state(client)
    assert late["due"] == [4]
    assert late["comparisons"]["audit"]["agreed"] == 1
    assert late["proof_gaps"] == [{"version": 4, "unresolved": 1, "contexts": 1}]
    await confirm(harness, await request(harness))
    assert transport.attempts == 16 and transport.writes == 10
    settled = await state(client)
    assert not settled["due"] and not settled["proof_gaps"]


async def test_one_fresh_review_covers_matching_gaps_only_and_cannot_be_reused(harness, monkeypatch):
    client, transport = harness
    await learn(harness)
    await enable(client, "assist")
    inflight = [await request(harness) for _ in range(3)]

    async def missing(*_):
        return "missing"

    with monkeypatch.context() as context:
        context.setattr("car_agent.learning.planner.readback", missing)
        for group in inflight:
            await confirm(harness, group)
    before = await state(client)
    assert before["proof_gaps"] == [{"version": 4, "unresolved": 3, "contexts": 1}]
    assert before["verified_applications"] == 0 and before["verified_pairs"] == 4
    repeat = await request(harness, sid=inflight[0]["session_id"])
    await confirm(harness, repeat)
    assert (await state(client))["proof_gaps"] == before["proof_gaps"]
    a, b = await request(harness), await request(harness)
    await confirm(harness, b)
    after = await state(client)
    assert after["recent"][0]["reviewed"] == 3 and after["due"] == []
    await confirm(harness, a)
    settled = await state(client)
    assert sum(row["reviewed"] for row in settled["recent"]) == 3
    assert not settled["proof_gaps"] and not settled["due"]
    assert "audit_targets" not in json.dumps(settled)
    assert not any("audit_targets" in m["content"] for m in transport.messages)

    # Withdraw both independent results. The unresolved needs and pause must return.
    for group in (a, b):
        await client.put(f"/api/tasks/{group['id']}/review", json={"is_bad_case": True})
    reopened = await state(client)
    assert reopened["proof_gaps"] == before["proof_gaps"] and reopened["due"] == [4]
    # After erasure a pending review must neither resurrect a rule nor clear future evidence.
    pending = await request(harness)
    await client.delete(STATE)
    await confirm(harness, pending)
    assert not (await state(client))["recent"]


async def test_local_stdio_receipts_survive_transport_and_teach_only_once(harness):
    """Exercise the actual subprocess used for writes without any remote credentials."""
    from car_agent.adapters.mcp_client import LocalMCPClient

    client, transport = harness
    backend = LocalMCPClient({"LIFEPLUS_DATA_PATH": settings.database_path})
    await backend.open()
    try:
        async def dispatch(name, arguments, task_id):
            if name == "maps_weather":
                return await transport.dispatch(name, arguments, task_id)
            assert name == "save_itinerary" and arguments["user_id"] == "tester"
            transport.writes += 1
            receipt = await backend.call(name, arguments)
            assert receipt["ok"] and not receipt.get("simulated")
            return receipt

        app.state.context.tool_queue.dispatcher = dispatch
        await learn(harness)
        await enable(client, "assist")
        transport.city = "南京"
        group = await request(harness)
        assert transport.writes == 4
        await confirm(harness, group)
        assert transport.attempts == 9 and transport.writes == 5
        report = await state(client)
        assert report["verified_applications"] == 1 and report["verified_pairs"] == 4
        assert not report["proof_gaps"]
        rows = await backend.call("list_itineraries", {"user_id": "tester"})
        assert len(rows["items"]) == 5
        assert json.loads(rows["items"][0]["details_json"])["city"] == "南京"
        assert (await backend.call("list_itineraries", {"user_id": "another"}))["items"] == []
        assert await state(client) == report and transport.writes == 5
    finally:
        await backend.close()
