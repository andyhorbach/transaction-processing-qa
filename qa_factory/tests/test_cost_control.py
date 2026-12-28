"""Budget guard and Responses API preflight tests; all HTTP is mocked."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.error import URLError

import pytest

from qa_factory.cost_control import CostBudgetExceeded, CostLedger, CostControlError
from qa_factory.providers import EstimateOnlyError, OpenAIResponsesProvider, ProviderError


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


def _provider(tmp_path: Path, *, budget: float = 0.1, estimate_only: bool = False) -> OpenAIResponsesProvider:
    return OpenAIResponsesProvider(
        api_key="sk-test-only",
        model="test-model",
        budget_usd=budget,
        input_usd_per_1m_tokens=1.0,
        output_usd_per_1m_tokens=10.0,
        max_output_tokens=1000,
        ledger_path=tmp_path / "cost-ledger.json",
        estimate_only=estimate_only,
    )


def test_estimate_only_counts_tokens_but_never_sends_generation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[str, dict]] = []

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        calls.append((request.full_url, payload))
        return FakeResponse({"input_tokens": 500})

    monkeypatch.setattr("qa_factory.providers.urlopen", fake_urlopen)
    provider = _provider(tmp_path, estimate_only=True)

    with pytest.raises(EstimateOnlyError) as raised:
        provider.generate(instructions="instructions", input_text="input", schema={"type": "object"})

    estimate = raised.value.estimate
    assert estimate["estimate_only"] is True
    assert estimate["generation_request_sent"] is False
    assert estimate["input_tokens"] == 500
    assert estimate["max_output_tokens"] == 1000
    assert estimate["within_budget"] is True
    assert len(calls) == 1
    assert calls[0][0].endswith("/responses/input_tokens")
    assert not (tmp_path / "cost-ledger.json").exists()


def test_generation_is_reserved_and_actual_usage_is_recorded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, dict]] = []

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        calls.append((request.full_url, payload))
        if request.full_url.endswith("/responses/input_tokens"):
            return FakeResponse({"input_tokens": 500})
        return FakeResponse({
            "id": "resp_test_123",
            "status": "completed",
            "usage": {
                "input_tokens": 500,
                "output_tokens": 80,
                "total_tokens": 580,
                "input_tokens_details": {"cached_tokens": 50},
                "output_tokens_details": {"reasoning_tokens": 20},
            },
            "output": [{
                "type": "message",
                "content": [{"type": "output_text", "text": "{\"ok\": true}"}],
            }],
        })

    monkeypatch.setattr("qa_factory.providers.urlopen", fake_urlopen)
    provider = _provider(tmp_path)
    assert provider.generate(instructions="instructions", input_text="input", schema={"type": "object"}) == {"ok": True}

    assert len(calls) == 2
    assert calls[1][0].endswith("/responses")
    assert calls[1][1]["max_output_tokens"] == 1000
    ledger = json.loads((tmp_path / "cost-ledger.json").read_text(encoding="utf-8"))
    entry = ledger["requests"][0]
    assert entry["status"] == "completed"
    assert entry["model"] == "test-model"
    assert entry["response_id"] == "resp_test_123"
    assert entry["usage"]["input_tokens"] == 500
    assert entry["usage"]["output_tokens"] == 80
    assert entry["usage"]["cached_input_tokens"] == 50
    assert entry["usage"]["reasoning_output_tokens"] == 20
    # Uses uncached input pricing conservatively: 500*1 + 80*10 USD per 1M.
    assert float(entry["actual_usd"]) == pytest.approx(0.0013)


def test_budget_overrun_blocks_generation_before_reserving_or_sending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        return FakeResponse({"input_tokens": 500})

    monkeypatch.setattr("qa_factory.providers.urlopen", fake_urlopen)
    provider = _provider(tmp_path, budget=0.005)

    with pytest.raises(CostBudgetExceeded):
        provider.generate(instructions="instructions", input_text="input", schema={"type": "object"})

    assert len(calls) == 1
    assert calls[0].endswith("/responses/input_tokens")
    assert not (tmp_path / "cost-ledger.json").exists()


def test_unknown_request_keeps_full_reservation_after_transport_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = 0

    def fake_urlopen(request, timeout):
        nonlocal calls
        calls += 1
        if calls == 1:
            return FakeResponse({"input_tokens": 500})
        raise URLError("connection dropped")

    monkeypatch.setattr("qa_factory.providers.urlopen", fake_urlopen)
    provider = _provider(tmp_path)

    with pytest.raises(ProviderError, match="OpenAI request failed"):
        provider.generate(instructions="instructions", input_text="input", schema={"type": "object"})

    ledger = json.loads((tmp_path / "cost-ledger.json").read_text(encoding="utf-8"))
    entry = ledger["requests"][0]
    assert entry["status"] == "failed_unknown"
    assert entry["reserved_usd"] == entry["estimated_max_cost_usd"]
    assert entry["actual_usd"] is None


def test_run_ledger_rejects_a_changed_budget(tmp_path: Path) -> None:
    path = tmp_path / "cost-ledger.json"
    first = CostLedger(
        path, budget_usd=0.10, input_usd_per_1m_tokens=1,
        output_usd_per_1m_tokens=10, max_output_tokens=1000,
    )
    first.reserve(input_tokens=500)

    second = CostLedger(
        path, budget_usd=0.20, input_usd_per_1m_tokens=1,
        output_usd_per_1m_tokens=10, max_output_tokens=1000,
    )
    with pytest.raises(CostControlError, match="different budget"):
        second.preview(100)
