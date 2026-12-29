from copy import deepcopy
from dataclasses import replace
import json

import httpx
import pytest
from pydantic import ValidationError

from car_agent.learning.repairs import repair_space
from car_agent.task_planning import GoalPlan
from evaluations.learning_openai import campaign, main, matched_models, source_digest
from evaluations.learning_probes import TrialGroup, make, probes, score
from evaluations.openai_meter import Ledger, NANO, RATES


def test_paid_resume_is_bound_to_the_repair_and_verification_implementation(monkeypatch):
    from pathlib import Path
    original = Path.read_bytes
    expected = source_digest()
    for name in ("evolution.py", "repairs.py", "execution_verification.py", "planner_cases.py"):
        monkeypatch.setattr(Path, "read_bytes", lambda path: b"changed" if path.name == name else original(path))
        assert source_digest() != expected


def test_teacher_uses_the_selected_value_even_when_the_wording_changes():
    probe = make(1234, "destination", "name")
    paraphrase = replace(probe, request=probe.request.replace("名称", "店名"))
    assert paraphrase.verified(probe.expected)
    assert not replace(paraphrase, selected_attribute="location").verified(probe.expected)


def test_clean_requests_are_blind_and_validation_cannot_modify_the_trained_state():
    seen = set()
    for wave in range(4):
        group = TrialGroup()
        for split, probe in probes(wave):
            assert probe.request not in seen
            seen.add(probe.request)
            assert probe.verified(probe.expected)
            assert probe.grade(probe.expected, clean=True)
            assert probe.messages(clean=True)[1]["content"] == probe.request
            assert probe.expected.model_dump_json() not in probe.messages()[1]["content"]
            assert repair_space(probe.draft)
            with pytest.raises(ValidationError):
                GoalPlan.model_validate(probe.draft)
            if split == "fit":
                group.observe(probe, True)
            else:
                frozen = deepcopy(group.policies)
                held = score(probe, probe.expected.model_dump_json(), "test", group, group.predict(probe))
                assert held["passed"] and "incorrect" not in held["methods"].values()
                damaged = score(probe, json.dumps(probe.draft), "clean", group, {})
                assert not damaged["valid"] and not damaged["passed"]
                assert "incorrect" not in damaged["methods"].values()
                assert frozen == group.policies


def test_rehearsal_separates_cost_free_oracle_predictions_and_refuses_implicit_spend(monkeypatch):
    def forbidden():
        pytest.fail("Opened a live connection during an offline rehearsal")

    monkeypatch.setattr("evaluations.learning_openai.client", forbidden)
    report = main(["--rounds", "2"])
    assert report["scope"] == "synthetic_oracle_rehearsal" and report["model_calls_with_usage"] == 0
    assert report["groups"]["oracle"]["test"]["n"] == 30
    transfer = report["groups"]["oracle"]["test"]["paired"]["transfer"]
    assert transfer["compared"] == 30 and transfer["net_correct"] == 0
    assert sum(transfer["gained"].values()) == sum(transfer["lost"].values()) > 0
    assert not transfer["new_errors"]
    for comparison in ("packing", "transfer_packed"):
        changes = report["groups"]["oracle"]["test"]["paired"][comparison]
        assert changes["net_correct"] == 4
        assert not changes["new_errors"] and not changes["lost"]
    assert report["groups"]["oracle"]["test"]["local_predictions"]["packed"]["correct"] == 20
    matched = report["groups"]["oracle"]["test"]["paired"]["versus_expanded"]
    assert not matched["gained"] and not matched["lost"] and not matched["new_errors"]
    for flags in (["--paired"], ["--run-live"], ["--budget-usd", "0.2"],
                  ["--run-live", "--journal", "out.sqlite3", "--target-usd", "1", "--budget-usd", "0.1"]):
        with pytest.raises(SystemExit):
            main(flags)


def test_paired_campaign_is_resume_safe_and_one_providers_labels_never_teach_the_other(tmp_path):
    calls = []
    truth = {p.messages(clean=clean)[1]["content"]: p.expected for _, p in probes(0) for clean in (False, True)}

    def respond(request):
        body = json.loads(request.content)
        model = body["model"]
        prompt = body["input"][1]["content"]
        calls.append(model)
        response = truth[prompt].model_dump_json() if model == "gpt-5.6-luna" else "{}"
        return httpx.Response(200, json={"model": model, "service_tier": "default", "status": "completed",
            "usage": {"input_tokens": 800, "output_tokens": 300, "total_tokens": 1100,
                      "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}},
            "output": [{"type": "message", "content": [{"type": "output_text", "text": response}]}]})

    journal = tmp_path / "trial.sqlite3"
    for resume in (False, True):
        ledger = Ledger(journal, {"cap": NANO}, resume=resume)
        try:
            with httpx.Client(transport=httpx.MockTransport(respond)) as connection:
                report, failed = campaign(list(RATES), 1, http=connection, ledger=ledger, target=NANO)
        finally:
            ledger.close()
        assert not failed and report["model_calls_with_usage"] == len(calls) == 138
        assert report["groups"]["gpt-5.6-luna"]["test"]["local_predictions"]["transfer"]["correct"] > 0
        assert report["groups"]["gpt-6.2-sol"]["test"]["local_predictions"]["transfer"] == {"abstained": 15}
        assert report["groups"]["gpt-6.2-sol"]["clean"]["contract_valid"] == 0
        assert report["groups"]["gpt-5.6-luna"]["clean"]["passed"] == 15
        clean = report["matched_models"]["clean"]
        assert clean["pairs"] == 15 and clean["both_passed"] == clean["neither_passed"] == 0
        assert clean["only_passed"] == {"gpt-5.6-luna": 15, "gpt-6.2-sol": 0}
        assert not any(clean["unpaired"].values())
        assert report["estimate_usd"][0] == report["estimate_usd"][1] < 1
        assert not report["target_reached"]
    assert "出行备忘".encode() not in journal.read_bytes()


def test_partial_pairs_do_not_bias_scores_or_matched_costs():
    def response(model, query, passed, price):
        return {"id": f"{model}/{query}", "score": {"phase": query.split("/")[1], "passed": passed},
                "usage": {"low": price, "high": price * 2}}

    rows = [response("a", "0/test/one", True, 1), response("b", "0/test/one", True, 3),
            response("a", "0/test/two", False, 2), response("b", "0/test/two", False, 4),
            response("a", "1/test/one", True, 999), response("b", "1/clean/one", False, 888)]
    result = matched_models(rows, ["a", "b"])
    assert result["test"] == {
        "pairs": 2, "both_passed": 1, "neither_passed": 1, "only_passed": {"a": 0, "b": 0},
        "unpaired": {"a": 1, "b": 0}, "paired_estimate_usd": {"a": [3/NANO, 6/NANO], "b": [7/NANO, 14/NANO]},
    }
    assert result["clean"]["pairs"] == 0 and result["clean"]["unpaired"] == {"a": 0, "b": 1}
    assert result["fit"]["pairs"] == 0
    assert matched_models(rows[::-1], ["a", "b"]) == result
    with pytest.raises(ValueError, match="Duplicate"):
        matched_models(rows + rows[:1], ["a", "b"])


def test_ambiguous_billing_stops_before_a_second_call(tmp_path):
    requests = []

    def lost(request):
        requests.append(request)
        raise httpx.ReadTimeout("test")

    ledger = Ledger(tmp_path / "failure.sqlite3", {"cap": NANO})
    try:
        with httpx.Client(transport=httpx.MockTransport(lost)) as http:
            for _ in range(2):
                report, failed = campaign(list(RATES), 1, http=http, ledger=ledger, target=NANO)
                assert failed and report["reserved_unsettled"] == 1 and len(requests) == 1
                assert report["estimate_usd"][0] == 0 < report["estimate_usd"][1]
    finally:
        ledger.close()
