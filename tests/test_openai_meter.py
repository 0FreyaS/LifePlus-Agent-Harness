import httpx
import pytest

from evaluations.openai_meter import ENDPOINT, LIMIT, Ledger, StopRun, amount, client, measure, payload, reserve, send


def reply(model="gpt-5.6-luna"):
    return {"model": model + "-2026-10-10", "service_tier": "default", "status": "completed",
            "usage": {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100,
                      "output_tokens_details": {"reasoning_tokens": 65},
                      "input_tokens_details": {"cached_tokens": 300, "cache_write_tokens": 200}},
            "output": [{"type": "reasoning"}, {"type": "message", "content": [
                {"type": "output_text", "text": "synthetic"}]}]}


def test_usage_preserves_reasoning_and_distinguishes_cache_reads_and_writes():
    model = "gpt-5.6-luna"
    result = reply()
    usage = measure(model, result)
    assert usage["low"] == usage["high"] == 500 * 200 + 300 * 20 + 200 * 250 + 100 * 1200
    assert usage["total"] == 1100 and usage["reasoning"] == 65
    detail = result["usage"]["input_tokens_details"]
    detail["cache_write_tokens_details"] = {"ttl_30m_tokens": 100, "ttl_12h_tokens": 100}
    assert measure(model, result)["high"] == usage["high"] + 100 * 250
    detail.pop("cache_write_tokens")
    detail.pop("cache_write_tokens_details")
    uncertain = measure(model, result)
    assert uncertain["low"] < usage["low"] < uncertain["high"]
    assert amount("0.012345678") == 12_345_678
    for invalid in ("", "unknown", "-1", "0", "NaN", "Infinity", "18.01", "0.0000000009"):
        with pytest.raises(ValueError):
            amount(invalid)


@pytest.mark.parametrize("case", ["higher_tier", "wrong_model", "total", "cache", "negative", "limit"])
def test_an_unexpected_bill_stops_the_run(case):
    response = reply()
    usage = response["usage"]
    if case == "higher_tier":
        response["service_tier"] = "priority"
    elif case == "wrong_model":
        response["model"] = "gpt-6.2-sol"
    elif case == "total":
        usage["total_tokens"] += 65
    elif case == "cache":
        usage["input_tokens_details"]["cached_tokens"] = 901
    elif case == "limit":
        usage.update(output_tokens=LIMIT + 1, total_tokens=LIMIT + 1001)
    else:
        usage["input_tokens_details"]["cache_write_tokens"] = -1
    with pytest.raises(StopRun):
        measure("gpt-5.6-luna", response)


def test_reservation_is_durable_and_uncertain_calls_cannot_be_reissued(tmp_path):
    path = tmp_path / "meter.sqlite3"
    body = payload("gpt-5.6-luna", [{"role": "user", "content": "raw request, do not save"}])
    bound = reserve(body)
    spec = {"cap": bound}
    ledger = Ledger(path, spec)
    assert ledger.begin("first", body) is None
    assert ledger.totals() == (0, bound, 1)
    ledger.close()
    with pytest.raises(ValueError):
        Ledger(path, spec)
    with pytest.raises(ValueError):
        Ledger(path, {"cap": 2 * bound}, resume=True)
    ledger = Ledger(path, spec, resume=True)
    for identifier in ("first", "second"):
        with pytest.raises(StopRun, match="Unsettled"):
            ledger.begin(identifier, body)
    usage = measure("gpt-5.6-luna", reply())
    with pytest.raises(StopRun):
        ledger.finish("first", {"low": 0, "high": bound + 1}, {})
    row = ledger.finish("first", usage, {"valid": True})
    assert ledger.begin("first", body) == row
    with pytest.raises(StopRun, match="changed"):
        ledger.begin("first", payload("gpt-6.2-sol", []))
    with pytest.raises(StopRun):
        ledger.finish("first", usage, {})
    with pytest.raises(StopRun, match="exceeds remaining"):
        ledger.begin("second", body)
    assert ledger.entries() == [row]
    assert ledger.totals() == (usage["low"], usage["high"], 0)
    ledger.close()
    assert b"raw request" not in path.read_bytes()


def test_transport_has_no_default_provider_credential_and_never_follows_redirects(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("MODEL_API_KEY", "unrelated")
    with pytest.raises(StopRun):
        client()
    monkeypatch.setenv("OPENAI_API_KEY", "unusable\nprivate credential")
    with pytest.raises(StopRun, match="Invalid API key format") as error:
        client()
    assert "private" not in str(error.value)
    with pytest.raises(ValueError):
        payload("unpriced", [])
    with pytest.raises(ValueError):
        reserve(payload("gpt-5.6-luna", [{"role": "user", "content": "x" * 33_000}]))
    requests = []

    def mock(request):
        requests.append(request)
        assert str(request.url) == ENDPOINT
        if len(requests) == 1:
            return httpx.Response(200, json=reply())
        return httpx.Response(307, headers={"location": "https://example.invalid/"},
                              text="private provider error")

    body = payload("gpt-5.6-luna", [])
    assert not body["store"] and "tools" not in body
    with httpx.Client(transport=httpx.MockTransport(mock)) as http:
        assert send(http, body)[1] == "synthetic"
        with pytest.raises(StopRun) as error:
            send(http, body)
        assert "private" not in str(error.value) and len(requests) == 2
