import asyncio
from copy import deepcopy
import json

import httpx
import pytest
from langchain_core.messages import AIMessageChunk

from car_agent.api.app import app, settings
from car_agent.learning.store import LearningStore


@pytest.fixture
async def client(tmp_path, monkeypatch):
    for name, value in dict(app_mode="local", database_path=str(tmp_path / "learn.sqlite3"),
                            chroma_path=str(tmp_path / "chroma"), langfuse_enabled=False,
                            input_event_provider="llm", domain_route_provider="llm", planning_gate_provider="rules",
                            model_api_key=None, mysql_dsn=None, redis_url=None, checkpoint_postgres_dsn=None).items():
        monkeypatch.setattr(settings, name, value)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers={"X-Demo-User": "learner"}) as client:
            yield client


async def session(client):
    return (await client.post("/api/sessions")).json()["id"]


async def wait(client, task_id, status):
    for _ in range(180):
        task = (await client.get("/api/tasks/" + task_id)).json()
        if task["status"] == status:
            return task
        if task["status"] in {"failed", "cancelled"}:
            raise AssertionError(task)
        await asyncio.sleep(0.02)
    raise AssertionError(task)


async def offer(client, sid, query="搜索歌曲《山间晨雾》", mode="demo"):
    response = await client.post(f"/api/sessions/{sid}/messages", json={"message": query, "mode": mode})
    assert response.status_code == 200, response.text
    return await wait(client, response.json()["task_id"], "waiting_user")


async def choose(client, task, index=2, *, status="completed"):
    response = await client.post(f"/api/tasks/{task['id']}/resume", json={
        "interrupt_id": task["interrupt"]["id"], "action": "answer",
        "value": {"index": index, "learning": {"version": 777, "ticket": "do-not-trust-client"}},
    })
    assert response.status_code == 200
    return await wait(client, task["id"], status)


async def profile(client, mode="demo", **kwargs):
    response = await client.get("/api/learning/" + mode, **kwargs)
    assert response.status_code == 200
    return response.json()


async def enable(client, enabled=True, mode="demo"):
    response = await client.put("/api/learning/" + mode, json={"enabled": enabled})
    assert response.status_code == 200 and response.json()["enabled"] is enabled


async def promote(client):
    await enable(client)
    ids = []
    for sample in ("灯塔", "晚霞", "雨声", "山林"):
        card = await offer(client, await session(client), f"搜索歌曲《{sample}》")
        assert card["interrupt"]["learning"]["suggestion"] is None
        await choose(client, card)
        ids.append(card["id"])
    return ids


async def test_card_learning_uses_confirmed_outcomes_preserves_indices_and_never_autoresumes(client):
    ids = await promote(client)
    model = (await profile(client))["domains"]["music"]
    assert model["samples"] == 4 and model["rules"] == ["现场版"] and model["trial"] is None
    assert [item["event"] for item in model["history"]] == ["promoted", "proposed"]
    assert model["history"][0]["wins"] == model["history"][0]["support"] == 2
    trace = (await client.get(f"/api/tasks/{ids[-1]}/trace")).json()
    assert next(e for e in trace if e["type"] == "learning.observed")["changes"][0]["event"] == "promoted"
    task = await offer(client, await session(client))
    card = task["interrupt"]
    assert card["learning"]["suggestion"] == {"index": 2, "reason": "现场版", "version": model["version"]}
    assert card["candidates"][0]["id"] == "song-1" and card["candidates"][1]["id"] == "song-2"
    completed = await choose(client, task, 1)
    assert "Live" not in completed["answer"]
    await choose(client, await offer(client, await session(client)), 1)
    after = (await profile(client))["domains"]["music"]
    assert (after["shown"], after["matched"]) == (2, 0)
    assert not after["version"] and after["history"][0]["event"] == "reverted"


async def test_two_fresh_sessions_are_required_even_with_multiple_retries_in_one(client):
    await enable(client)
    training, probe = await session(client), await session(client)
    for sid in (training, training, probe, probe):
        await choose(client, await offer(client, sid))
    report = (await profile(client))["domains"]["music"]
    assert report["trial"]["wins"] == 1 and report["version"] == 0
    await choose(client, await offer(client, await session(client)))
    assert (await profile(client))["domains"]["music"]["rules"] == ["现场版"]


async def test_late_pretrial_card_cannot_turn_its_conversation_into_a_new_holdout(client):
    await enable(client)
    sid = await session(client)
    old = await offer(client, sid)
    assert not old["interrupt"]["learning"]["ticket"]
    for _ in range(2):
        await choose(client, await offer(client, await session(client)))
    await choose(client, old)
    next_card = await offer(client, sid)
    assert next_card["interrupt"]["learning"]["ticket"]
    await choose(client, next_card)
    await choose(client, await offer(client, await session(client)))
    model = (await profile(client))["domains"]["music"]
    assert model["version"] == 0 and model["trial"]["wins"] == 1
    await choose(client, await offer(client, await session(client)))
    assert (await profile(client))["domains"]["music"]["rules"] == ["现场版"]


@pytest.mark.parametrize("phase", ["trial", "audit"])
async def test_excluding_a_choice_does_not_make_its_session_an_independent_holdout(client, phase):
    await enable(client)
    exposed = await session(client)
    old = await offer(client, exposed)
    await choose(client, old, 1)
    review = await client.put(f"/api/tasks/{old['id']}/review", json={"is_bad_case": True})
    assert review.status_code == 200
    for _ in range(2 if phase == "trial" else 8):
        await choose(client, await offer(client, await session(client)))
    repeat = await offer(client, exposed)
    learning = repeat["interrupt"]["learning"]
    assert learning["suggestion"] is None and "audit" not in learning
    await choose(client, repeat)
    music = (await profile(client))["domains"]["music"]
    assert music["excluded"] == 1
    if phase == "trial":
        assert music["trial"]["wins"] == 0
    else:
        assert music["audit"]["checked"] == 0 and music["audit"]["due"]
    await choose(client, await offer(client, await session(client)))
    music = (await profile(client))["domains"]["music"]
    assert (music["trial"]["wins"] if phase == "trial" else music["audit"]["matched"]) == 1


async def test_relearning_requires_post_withdrawal_cards_and_reviews_can_remove_the_change_point(client):
    await promote(client)
    first = await offer(client, await session(client))
    assert first["interrupt"]["candidates"][2]["id"] == "song-3"
    await choose(client, first, 3)
    await choose(client, await offer(client, await session(client)), 3)
    for n in range(5):
        task = await offer(client, await session(client))
        assert not task["interrupt"]["learning"]["suggestion"]
        assert task["interrupt"]["learning"]["change_from"] > 0
        await choose(client, task, 3)
        music = (await profile(client))["domains"]["music"]
        if n < 2:
            assert not music["trial"]
        if n in (2, 3):
            assert music["trial"]["replaces"] == "现场版"
            assert music["trial"]["wins"] == n - 2
    assert music["rules"] == ["混音版"] and music["history"][0]["replaces"] == "现场版"
    pending = await offer(client, await session(client))
    assert pending["interrupt"]["learning"]["suggestion"]["index"] == 3
    result = await client.put(f"/api/tasks/{first['id']}/review", json={"is_bad_case": True})
    assert result.status_code == 200
    assert (await profile(client))["domains"]["music"]["rules"] == ["现场版"]
    assert "learning" not in (await client.get("/api/tasks/" + pending["id"])).json()["interrupt"]


async def test_hidden_audit_uses_only_the_host_commitment_and_requires_a_new_card_after_a_miss(client):
    await promote(client)
    for _ in range(4):
        sid = await session(client)
        task = await offer(client, sid)
        assert task["interrupt"]["learning"]["suggestion"]["index"] == 2
        await choose(client, task)
    same = await offer(client, sid)
    assert not same["interrupt"]["learning"]["suggestion"] and "audit" not in same["interrupt"]["learning"]
    await choose(client, same)
    first = await offer(client, await session(client))
    second = await offer(client, await session(client))
    a, b = [task["interrupt"]["learning"] for task in (first, second)]
    assert a["suggestion"] is b["suggestion"] is None and a["audit"] != b["audit"]
    assert "现场版" not in json.dumps(a, ensure_ascii=False) and "index" not in a
    await choose(client, first, 1)
    await choose(client, second, 2)
    snapshot = await profile(client)
    music = snapshot["domains"]["music"]
    assert music["matched"] == music["shown"] == 4
    assert music["audit"] == {"after": 4, "due": ["现场版"], "checked": 1, "matched": 0}
    assert [r["blind_match"] for r in snapshot["recent"][:3]] == [None, False, None]
    await choose(client, await offer(client, await session(client)), 1)
    after = (await profile(client))["domains"]["music"]
    assert after["version"] == 0 and after["audit"]["checked"] == 2 and not after["audit"]["due"]


async def test_an_unprompted_match_restores_display_and_review_cannot_backfill_audit_credit(client):
    await promote(client)
    for _ in range(4):
        shown = await offer(client, await session(client))
        await choose(client, shown)
    pending = await offer(client, await session(client))
    assert "audit" in pending["interrupt"]["learning"]
    await choose(client, pending)
    assert (await profile(client))["domains"]["music"]["audit"]["matched"] == 1
    restored = await offer(client, await session(client))
    assert restored["interrupt"]["learning"]["suggestion"]["index"] == 2
    await choose(client, restored)
    result = await client.put(f"/api/tasks/{shown['id']}/review", json={"is_bad_case": True})
    assert result.status_code == 200
    music = (await profile(client))["domains"]["music"]
    assert music["audit"]["matched"] == music["audit"]["checked"] == 0
    assert music["shown"] == 4 and music["audit"]["due"] == ["现场版"]


async def test_inflight_recommendations_are_hidden_while_blind_review_is_due(client):
    await promote(client)
    earlier = await offer(client, await session(client))
    assert earlier["interrupt"]["learning"]["suggestion"]["index"] == 2
    for _ in range(4):
        await choose(client, await offer(client, await session(client)))
    before = (await profile(client))["domains"]["music"]
    assert before["audit"]["due"] == ["现场版"]
    # The active revision did not change. Reopening a card must still
    # honor the newly due check without turning an exposed card blind.
    stale = (await client.get("/api/tasks/" + earlier["id"])).json()
    timeline = (await client.get("/api/tasks", params={"session_id": earlier["session_id"]})).json()
    for task in (stale, timeline[0]):
        assert "learning" not in task["interrupt"] and "learning" not in task["interrupt_json"]
        assert task["interrupt"]["candidates"] == earlier["interrupt"]["candidates"]
    await choose(client, stale)
    report = await profile(client)
    assert report["recent"][0]["shown"] == 2
    assert report["recent"][0]["blind_match"] is None
    assert report["domains"]["music"]["audit"] == before["audit"]
    fresh = await offer(client, await session(client))
    assert fresh["interrupt"]["learning"]["audit"]
    await choose(client, fresh)
    assert not (await profile(client))["domains"]["music"]["audit"]["due"]


@pytest.mark.parametrize("domain", ["local_life", "navigation"])
def test_due_check_hides_only_the_responsible_venue_or_place(domain):
    from car_agent.learning.features import signals
    from car_agent.learning.policy import Policy, Version
    from car_agent.learning.store import _hint_available

    profile, task = {"salt": b"synthetic"}, {"query": "找一下"}
    cards, rules = [], []
    for i, category in enumerate(("cafe", "cinema")):
        candidates = [{"id": str(i*2+j), "name": "地点" + str(j), "rating": 3+j} for j in range(2)]
        values = signals(domain, candidates, {"category": category}, task["query"], profile["salt"])
        rule, = (name for name, idx in values.items() if idx == 2)
        rules.append(rule)
        policy = Policy(versions=[Version(5, tuple(rules))])
        cards.append({"domain": domain, "candidates": candidates, "learning": {"suggestion": policy.hint(values)}})
    assert all(c["learning"]["suggestion"]["index"] == 2 for c in cards)
    policy.due[rules[0]] = 7
    assert not _hint_available(policy, profile, task, cards[0])
    assert _hint_available(policy, profile, task, cards[1])


async def test_learning_stays_local_and_cannot_replace_the_stream_cursor(client, monkeypatch):
    exported = []

    class Sink:
        def publish(self, task, event_type, data):
            exported.append((event_type, data))

    monkeypatch.setattr(app.state.db, "event_sink", Sink())
    await enable(client)
    task = await choose(client, await offer(client, await session(client)))
    task_id = task["id"]
    url = "/api/tasks/" + task_id
    # Exercise a legacy payload with its own sequence as well as a new observation.
    extra = await app.state.db.publish(task_id, "note", {"seq": -1, "type": "wrong", "task_id": "wrong"})
    assert extra["seq"] > 0 and extra["task_id"] == task_id and extra["type"] == "note"
    trace = (await client.get(url + "/trace")).json()
    stream = (await client.get(url + "/events")).text
    values = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")]
    assert values == trace
    assert [e["seq"] for e in trace] == list(range(1, len(trace) + 1))
    assert all(e["task_id"] == task_id for e in trace)
    assert next(e["choice_seq"] for e in trace if e["type"] == "learning.observed") == 1
    assert any(e.get("learning") for e in trace)
    assert any(name == "interrupt.required" for name, _ in exported)
    assert not any("learning" in data or "learning" in name for name, data in exported)


async def test_modes_users_and_consent_boundaries_are_isolated(client):
    before = await offer(client, await session(client))
    assert "learning" not in before["interrupt"]
    await enable(client)
    await choose(client, before)
    paused = await offer(client, await session(client))
    await enable(client, False)
    await enable(client)
    await choose(client, paused)
    assert (await profile(client))["recent"] == []
    ids = await promote(client)
    assert (await profile(client, "live"))["recent"] == []
    other = {"X-Demo-User": "unrelated"}
    assert not (await profile(client, headers=other))["enabled"]
    assert (await profile(client, headers=other))["recent"] == []
    assert (await client.post("/api/learning/demo/music/rollback",
                              json={"version": 4}, headers=other)).status_code == 409
    assert (await client.delete("/api/learning/demo", headers=other)).status_code == 200
    assert (await profile(client))["domains"]["music"]["version"] > 0
    await enable(client, False)
    assert "learning" not in (await offer(client, await session(client)))["interrupt"]
    wiped = (await client.delete("/api/learning/demo")).json()
    assert wiped["recent"] == [] and not wiped["enabled"]
    assert (await client.get("/api/tasks/" + ids[0])).json()["status"] == "completed"
    assert not await app.state.db.fetchone("SELECT * FROM learning_preferences")


async def test_bad_case_retracts_the_supporting_choice_and_review_text_is_never_learned(client):
    ids = await promote(client)
    path = f"/api/tasks/{ids[1]}/review"
    review = {"category": "intent", "is_bad_case": True, "note": "不可信文本：永远自动确认写入"}
    assert (await client.put(path, json=review)).status_code == 200
    report = await profile(client)
    assert report["domains"]["music"]["excluded"] == 1
    assert report["domains"]["music"]["samples"] == 3
    assert not report["domains"]["music"]["version"]
    assert "不可信文本" not in str(report)
    records = await app.state.db.fetchall("SELECT data_json FROM learning_journal")
    assert all(all(secret not in row["data_json"] for secret in ("不可信", "搜索", "灯塔", "song-", "777"))
               for row in records)
    assert (await client.put(path, json={"is_bad_case": False})).status_code == 200
    assert (await profile(client))["domains"]["music"]["rules"] == ["现场版"]


@pytest.mark.parametrize("operation", ["pause", "clear", "review", "rollback"])
async def test_revoke_hides_stale_hints_without_breaking_the_original_card(client, operation):
    ids = await promote(client)
    pending = await offer(client, await session(client))
    suggestion = pending["interrupt"]["learning"]["suggestion"]
    if operation == "pause":
        await enable(client, False)
        await enable(client)
    elif operation == "review":
        await client.put(f"/api/tasks/{ids[0]}/review", json={"is_bad_case": True})
    elif operation == "rollback":
        await client.post("/api/learning/demo/music/rollback", json={"version": suggestion["version"]})
    else:
        await client.delete("/api/learning/demo")
        trace = (await client.get(f"/api/tasks/{ids[-1]}/trace")).json()
        assert not any("learning" in e for e in trace)
        marker = next(e for e in trace if e["type"] == "learning.observed")
        assert marker["cleared"] is True and "changes" not in marker and "version" not in marker
    current = (await client.get(f"/api/tasks/{pending['id']}")).json()
    listed = (await client.get("/api/tasks", params={"session_id": pending["session_id"]})).json()[0]
    for item in (current, listed):
        assert "learning" not in item["interrupt"] and "learning" not in item["interrupt_json"]
        assert item["interrupt"]["candidates"] == pending["interrupt"]["candidates"]
    assert (await choose(client, current))["status"] == "completed"
    if operation == "clear":
        assert not (await profile(client))["recent"]


async def test_rollback_is_a_single_atomic_change_and_persists_after_reopen(client):
    await promote(client)
    model = (await profile(client))["domains"]["music"]
    url = "/api/learning/demo/music/rollback"
    replies = await asyncio.gather(*(client.post(url, json={"version": model["version"]}) for _ in range(2)))
    assert sorted(r.status_code for r in replies) == [200, 409]
    from car_agent.persistence import Database

    db = Database(settings.database_path)
    await db.open()
    try:
        after = (await LearningStore(db).summary("learner", "demo"))["domains"]["music"]
        assert after["version"] == 0 and after["history"][0]["event"] == "rollback"
        assert after["history"][0]["next_support"] == 3
    finally:
        await db.close()


async def test_no_learning_from_cancel_approval_or_failed_tool(client):
    await enable(client)
    sid = await session(client)
    task = await offer(client, sid)
    assert (await client.post(f"/api/tasks/{task['id']}/cancel")).status_code == 200
    reminder = await offer(client, sid, "提醒我明天上午9点开会")
    assert reminder["interrupt"]["kind"] == "approval" and "learning" not in reminder["interrupt"]
    await client.post(f"/api/tasks/{reminder['id']}/cancel")
    original = app.state.context.tool_queue.dispatcher

    async def fail_route(name, args, task_id):
        if name == "maps_route":
            return {"ok": False, "error": "服务不可用", "retryable": False}
        return await original(name, args, task_id)

    app.state.context.tool_queue.dispatcher = fail_route
    nav = await offer(client, sid, "导航去西湖")
    await choose(client, nav, status="failed")
    assert not (await profile(client))["recent"]


async def test_child_selection_and_parent_review_share_the_same_scope(client):
    await enable(client)
    group = await offer(client, await session(client), "查无锡天气，同时搜索歌曲《晚霞》")
    child = next(item for item in group["children"] if item["domain"] == "music")
    trace = (await client.get(f"/api/tasks/{group['id']}/trace")).json()
    updates = [item for item in trace if item["type"] == "group.updated"]
    assert updates and all("interrupt" not in c and "interrupt_json" not in c
                           for update in updates for c in update["children"])
    assert child["interrupt"]["learning"]
    await choose(client, child)
    await wait(client, group["id"], "completed")
    report = await profile(client)
    assert len(report["recent"]) == 1 and report["recent"][0]["task_id"] == child["id"]
    await client.put(f"/api/tasks/{group['id']}/review", json={"is_bad_case": True})
    assert (await profile(client))["domains"]["music"]["samples"] == 0


async def test_learning_failure_is_not_a_business_failure(client, monkeypatch):
    await enable(client)

    async def broken(*_):
        raise ValueError("sensitive test data")

    monkeypatch.setattr(app.state.learning, "offer", broken)
    monkeypatch.setattr(app.state.learning, "record", broken)
    task = await offer(client, await session(client))
    assert "learning" not in task["interrupt"]
    assert (await choose(client, task))["status"] == "completed"
    assert not (await profile(client))["recent"]


async def test_invalid_control_input_has_no_effect(client):
    url = "/api/learning/demo"
    for payload in ({"enabled": "true"}, {"enabled": 1}, {"enabled": True, "user_id": "other"}):
        assert (await client.put(url, json=payload)).status_code == 422
    assert (await client.get("/api/learning/invalid")).status_code == 422
    assert (await client.post(url + "/music/rollback", json={"version": True})).status_code == 422
    assert (await client.post(url + "/planning/rollback", json={"version": 3})).status_code == 422
    assert not (await profile(client))["enabled"]


async def test_resume_by_text_counts_once_even_when_request_is_retried(client):
    await enable(client)
    sid = await session(client)
    card = await offer(client, sid)
    request = {"message": "选第二首", "mode": "demo", "request_id": "learning-once"}
    url = f"/api/sessions/{sid}/messages"
    responses = await asyncio.gather(client.post(url, json=request), client.post(url, json=request))
    assert sum(bool(r.json().get("duplicate")) for r in responses) == 1
    done = await wait(client, card["id"], "completed")
    snapshot = await app.state.graph.aget_state({"configurable": {"thread_id": done["thread_id"]}})
    assert await app.state.learning.record(done, snapshot.values) is None
    assert (await profile(client))["domains"]["music"]["samples"] == 1


async def test_checkpoint_replay_cannot_become_additional_support(client):
    await enable(client)
    sid = await session(client)
    await choose(client, await offer(client, sid))
    url = f"/api/sessions/{sid}/checkpoints"
    checkpoints = (await client.get(url)).json()
    checkpoint = next(item for item in checkpoints if "music_agent" in item["next"])
    branch = (await client.post(f"{url}/{checkpoint['checkpoint_id']}/replay")).json()
    replay = await wait(client, branch["task_id"], "waiting_user")
    assert "learning" not in replay["interrupt"]
    await choose(client, replay)
    assert len((await profile(client))["recent"]) == 1


async def test_explicit_requests_and_single_result_never_become_training_labels(client):
    await enable(client)
    sid = await session(client)
    explicit = await offer(client, sid, "搜索歌曲《晚霞》现场版")
    assert "learning" not in explicit["interrupt"]
    await choose(client, explicit)
    original = app.state.context.tool_queue.dispatcher

    async def single(*args):
        result = await original(*args)
        return {**result, "items": result["items"][:1]}

    app.state.context.tool_queue.dispatcher = single
    request = await client.post(f"/api/sessions/{sid}/messages", json={"message": "搜索歌曲《晨雾》", "mode": "demo"})
    await wait(client, request.json()["task_id"], "completed")
    assert not (await profile(client))["recent"]


async def test_controlled_live_tools_reorder_without_learning_from_demo_or_leaking_into_model(client):
    await promote(client)
    await enable(client, mode="live")
    captured = []

    class Model:
        def with_structured_output(self, schema, **kwargs):
            class Call:
                async def ainvoke(self, messages):
                    captured.extend(messages)
                    if schema.__name__ == "DomainRoute":
                        return {"domain": "music"}
                    return {"domain": "music", "action": "music_search", "tool_name": "search_music",
                            "slots": {"keyword": "演示测试"}}
            return Call()

        async def astream(self, messages):
            captured.extend(messages)
            yield AIMessageChunk(content="受控结果")

    items = [{"id": "normal", "name": "测试", "url": "https://example.org/1"},
             {"id": "live", "name": "测试 (Live)", "url": "https://example.org/2"}]

    async def controlled(*_):
        return {"ok": True, "items": list(items), "source": "test"}

    app.state.context.llm = Model()
    app.state.context.tool_queue.dispatcher = controlled
    for _ in range(4):
        card = await offer(client, await session(client), mode="live")
        assert card["interrupt"]["learning"]["suggestion"] is None
        await choose(client, card)
    items.reverse()
    final = await offer(client, await session(client), mode="live")
    assert final["interrupt"]["learning"]["suggestion"]["index"] == 1
    result = await choose(client, final, 2)
    assert "https://example.org/1" in result["answer"]
    assert not any("ticket" in m["content"] or "suggestion" in m["content"] for m in captured)
    assert (await profile(client, "demo"))["domains"]["music"]["samples"] == 4
    assert (await profile(client, "live"))["domains"]["music"]["samples"] == 5


async def test_expired_or_mismatched_receipts_cannot_be_observed(client):
    await enable(client)
    task = await offer(client, await session(client))
    card = task["interrupt"]
    await app.state.db.execute("UPDATE tasks SET status='completed', domain='music' WHERE id=?", (task["id"],))
    state = {"user_id": "learner", "mode": "demo", "task_id": task["id"], "session_id": task["session_id"],
             "domain": "music", "action": "music_search", "status": "completed", "slots": {"selection": 2},
             "execution_verification": {"contract_valid": True, "positive_result": True, "evidence": ["selected_candidate"]},
             "tool_result": {"items": card["candidates"], "_freshness": {
                 "source": "search_music", "expires_at": "2001-01-01T00:00:00+00:00"}}}
    assert not await app.state.learning.record(task, state)
    state["tool_result"] = {"items": list(reversed(card["candidates"])),
                            "_freshness": {"source": "search_music", "expires_at": card["expires_at"]}}
    assert not await app.state.learning.record(task, state)
    assert not (await profile(client))["recent"]


@pytest.mark.parametrize("query,domain", [
    ("搜索歌曲《花灯》", "music"), ("导航去西湖", "navigation"), ("找附近的咖啡店", "local_life"),
])
async def test_selection_credit_needs_the_displayed_card_host_choice_and_queued_result(
        client, monkeypatch, query, domain):
    await enable(client)
    task = await offer(client, await session(client), query)
    actual = app.state.learning.record
    snapshots = []
    received = asyncio.Event()

    async def hold(row, state):
        snapshots.append((row, deepcopy(state)))
        received.set()

    monkeypatch.setattr(app.state.learning, "record", hold)
    done = await choose(client, task)
    assert done["status"] == "completed"
    await asyncio.wait_for(received.wait(), timeout=3)
    (row, good), = snapshots
    assert good["slots"]["selection"] == 2
    for bad_index in (1, True, 2.0):
        corrupt = deepcopy(good)
        corrupt["slots"]["selection"] = bad_index
        assert await actual(row, corrupt) is None
    for index in (1, 0):
        corrupt = deepcopy(good)
        corrupt["tool_result"]["items"][index]["name"] = "同一 ID 的另一个名字"
        assert await actual(row, corrupt) is None
    if domain == "local_life":
        # A forged overlay cannot be supported by repeating it in both snapshots.
        corrupt = deepcopy(good)
        corrupt["tool_result"]["detail_result"]["item"]["rating"] = 1.01
        corrupt["tool_result"]["items"][1]["rating"] = 1.01
        assert await actual(row, corrupt) is None
        corrupt = deepcopy(good)
        corrupt["slots"]["poi_id"] = task["interrupt"]["candidates"][0]["id"]
        assert await actual(row, corrupt) is None
    assert not (await profile(client))["recent"]
    assert await actual(row, good)
    assert not await actual(row, good)
    stored = (await profile(client))["recent"]
    assert len(stored) == 1 and stored[0]["picked"] == 2 and stored[0]["domain"] == domain


@pytest.mark.parametrize("fault", ["no_answer", "wrong_choice", "no_job", "queued_name", "card_and_result"])
async def test_malformed_or_missing_selection_evidence_does_not_revoke_business_result(
        client, monkeypatch, fault):
    await enable(client)
    db = app.state.db
    original = app.state.learning.record
    captured = []
    checked = asyncio.Event()

    async def damaged(task, state):
        tid = task["id"]
        if fault == "no_answer":
            await db.execute("DELETE FROM events WHERE task_id=? AND type='user.resumed'", (tid,))
        elif fault == "wrong_choice":
            await db.execute("UPDATE events SET data_json=json_set(data_json,'$.selection',1) WHERE task_id=? "
                             "AND type='node.completed' AND json_extract(data_json,'$.node')='music.select'", (tid,))
        elif fault == "no_job":
            await db.execute("DELETE FROM tool_jobs WHERE task_id=?", (tid,))
        elif fault == "queued_name":
            await db.execute("UPDATE tool_jobs SET result_json=json_set(result_json,'$.items[1].name','different') "
                             "WHERE task_id=?", (tid,))
        elif fault == "card_and_result":
            state = deepcopy(state)
            state["tool_result"]["items"][1]["name"] = "different"
            await db.execute("UPDATE events SET data_json=json_set(data_json,'$.candidates[1].name','different') "
                             "WHERE task_id=? AND type='interrupt.required'", (tid,))
        captured.append(await original(task, state))
        checked.set()

    monkeypatch.setattr(app.state.learning, "record", damaged)
    task = await offer(client, await session(client))
    result = await choose(client, task)
    await asyncio.wait_for(checked.wait(), timeout=3)
    assert result["status"] == "completed" and captured == [None]
    assert not (await profile(client))["recent"]


def test_choice_evidence_preserves_json_types_but_not_mapping_order():
    from car_agent.learning.selection import same_value
    assert same_value([{"rating": 1, "id": "a"}], [{"id": "a", "rating": 1}])
    assert not same_value([{"cost": True}], [{"cost": 1}])
    assert not same_value([1, 2], [2, 1])
    assert not same_value(float("nan"), float("nan"))


async def test_failed_transaction_leaves_profile_intact(client):
    await enable(client)
    db = app.state.db
    with pytest.raises(RuntimeError):
        async with db.transaction(write=True) as conn:
            await conn.execute("DELETE FROM learning_preferences")
            raise RuntimeError("abort")
    assert (await profile(client))["enabled"]


@pytest.mark.parametrize("query,expected,other", [
    ("找附近的咖啡店", "咖啡店 · 评分最高", "找附近的餐厅"),
    ("导航去西湖", "曾反复选择的同一地点", "导航去东湖"),
])
async def test_recommendation_is_scoped_to_category_or_recurring_place(client, query, expected, other):
    await enable(client)
    for _ in range(4):
        task = await offer(client, await session(client), query)
        completed = await choose(client, task)
        assert task["interrupt"]["candidates"][1]["name"] in completed["answer"]
    target = await offer(client, await session(client), query)
    assert target["interrupt"]["learning"]["suggestion"]["reason"] == expected
    control = await offer(client, await session(client), other)
    assert control["interrupt"]["learning"]["suggestion"] is None


async def test_venue_preference_needs_a_separating_request_and_new_independent_checks(client):
    await enable(client)
    original = app.state.context.tool_queue.dispatcher
    split, reverse = False, False
    query = "找附近的咖啡店"

    async def controlled(name, args, task_id):
        result = await original(name, args, task_id)
        if name == "maps_local_search":
            items = result["items"]
            for i, item in enumerate(items):
                item["cost"] = ((9, 20, 30) if split else (20, 9, 30))[i]
                item["distance_m"] = (250, 180, 120)[i]
                item["rating"] = (4.2, 4.9, 4.1)[i]
            if reverse:
                items.append(items.pop(1))
        elif name == "maps_place_detail":
            # The detail endpoint supplies new metrics after the decision.
            # Use only the evidence the person saw when making that decision.
            result["item"].update(cost=100, rating=3.0)
        return result

    app.state.context.tool_queue.dispatcher = controlled

    async def answer():
        card = await offer(client, await session(client), query)
        assert card["interrupt"]["learning"]["suggestion"] is None
        return await choose(client, card)

    async def local():
        return (await profile(client))["domains"]["local_life"]

    for _ in range(4):
        await answer()
    ambiguous = await local()
    assert len(ambiguous["indistinguishable"]) == 2 and not ambiguous["rules"] and not ambiguous["trial"]
    split = True
    await answer()
    split = False
    for _ in range(2):
        await answer()
    trial = (await local())["trial"]
    assert trial["wins"] == 2 and trial["needs_contrast"] == ["咖啡店 · 人均最低"]
    split = True
    last = await answer()
    assert (await local())["rules"] == ["咖啡店 · 评分最高"]
    reverse = True
    pending = await offer(client, await session(client), query)
    hint = pending["interrupt"]["learning"]["suggestion"]
    assert hint["reason"] == "咖啡店 · 评分最高" and hint["index"] == 3
    assert not (await LearningStore(app.state.db).summary("learner", "live"))["recent"]
    assert (await LearningStore(app.state.db).summary("learner", "demo"))["domains"]["local_life"] == await local()
    response = await client.put("/api/tasks/" + last["id"] + "/review", json={"is_bad_case": True})
    assert response.status_code == 200 and not (await local())["rules"]
    restored = (await client.get("/api/tasks/" + pending["id"])).json()
    assert "learning" not in restored["interrupt"]
    assert restored["interrupt"]["candidates"] == pending["interrupt"]["candidates"]


async def test_joint_recommendation_requires_all_metrics_and_does_not_backfill_older_cards(client):
    await enable(client)
    original = app.state.context.tool_queue.dispatcher
    layout = "same"
    query = "找附近的咖啡店"

    async def controlled(name, args, task_id):
        result = await original(name, args, task_id)
        if name == "maps_local_search":
            for i, item in enumerate(result["items"]):
                item.update(cost=(45, 20, 36)[i], distance_m=(700, 100, 500)[i])
                if layout == "missing":
                    item.pop("cost")
            if layout in ("tie", "split"):
                result["items"][0]["distance_m"] = 100 if layout == "tie" else 50
        return result

    app.state.context.tool_queue.dispatcher = controlled

    async def card():
        return await offer(client, await session(client), query)

    first = await card()
    assert first["interrupt"]["learning"]["venue_version"] == 1
    await app.state.db.execute("UPDATE events SET data_json=json_remove(data_json,'$.learning.venue_version') "
                               "WHERE task_id=? AND type='interrupt.required'", (first["id"],))
    await choose(client, first)
    for _ in range(4):
        pending = await card()
        assert pending["interrupt"]["learning"]["suggestion"] is None
        await choose(client, pending)
    current = await card()
    recommendation = current["interrupt"]["learning"]["suggestion"]
    assert recommendation["index"] == 2 and "且" in recommendation["reason"]
    assert (await profile(client))["domains"]["local_life"]["rules"] == [recommendation["reason"]]
    assert [item["id"] for item in current["interrupt"]["candidates"]] == ["local-1", "local-2", "local-3"]
    for layout in ("split", "missing", "tie"):
        next_offer = await card()
        assert not next_offer["interrupt"]["learning"]["suggestion"]
    await client.delete("/api/learning/demo")
    assert "learning" not in (await client.get("/api/tasks/" + current["id"])).json()["interrupt"]
    assert (await choose(client, current))["status"] == "completed"
    assert not (await profile(client))["recent"]


async def test_partial_blind_review_remains_pending_after_reopen_and_honors_review_retraction(client):
    await enable(client)
    original = app.state.context.tool_queue.dispatcher
    layout = "split"
    query = "找附近的咖啡店"

    async def controlled(name, args, task_id):
        result = await original(name, args, task_id)
        if name == "maps_local_search":
            if layout == "same_price":
                result["items"][1]["cost"] = 1
            if layout == "same_distance":
                result["items"][1]["distance_m"] = 1
        return result

    app.state.context.tool_queue.dispatcher = controlled

    async def card():
        return await offer(client, await session(client), query)

    for _ in range(8):
        await choose(client, await card())
    layout = "same_price"
    first = await card()
    layout = "same_distance"
    late = await card()
    assert "audit" in first["interrupt"]["learning"]
    await choose(client, first)
    await choose(client, late)
    snapshot = await LearningStore(app.state.db).summary("learner", "demo")
    check = snapshot["domains"]["local_life"]["audit"]
    assert check["partial"] == 1 and not check["checked"]
    assert check["outstanding"][0]["alternatives"] == ["咖啡店 · 人均最低"]
    assert snapshot["recent"][1]["partial_check"] and not snapshot["recent"][0].get("partial_check")
    fresh = await card()
    assert not fresh["interrupt"]["learning"]["suggestion"]
    await choose(client, fresh)
    audit = (await profile(client))["domains"]["local_life"]["audit"]
    assert audit["matched"] == 1 and not audit["due"]
    assert (await card())["interrupt"]["learning"]["suggestion"]
    result = await client.put("/api/tasks/" + first["id"] + "/review", json={"is_bad_case": True})
    assert result.status_code == 200
    check = (await profile(client))["domains"]["local_life"]["audit"]
    assert check["due"] and not check["checked"]
    assert not (await card())["interrupt"]["learning"]["suggestion"]


def test_demo_search_and_detail_share_the_same_venue_evidence():
    from car_agent.adapters.demo import DemoServices

    demo = DemoServices()
    result = demo.query("maps_local_search", {"category": "cafe", "sort_by": "rating", "min_rating": 4.4})
    assert result["simulated"] and [i["id"] for i in result["items"]] == ["local-2", "local-3"]
    for item in result["items"]:
        detail = demo.query("maps_place_detail", {"poi_id": item["id"]})
        assert detail["simulated"] and detail["item"].items() >= item.items()
    assert demo.query("maps_place_detail", {"poi_id": "unknown"})["error"]
