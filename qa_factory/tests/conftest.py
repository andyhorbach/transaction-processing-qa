"""Shared pytest guardrails for the QA Factory test suite."""

import pytest


@pytest.fixture(autouse=True)
def block_live_provider_network(monkeypatch):
    """Prevent accidental billable provider calls from any automated test."""
    def deny_live_request(*args, **kwargs):
        raise AssertionError(
            "Live provider network requests are blocked in tests; use a fake provider or mocked transport."
        )

    monkeypatch.setattr("qa_factory.providers.urlopen", deny_live_request)
