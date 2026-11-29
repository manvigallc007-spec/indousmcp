"""Suite-wide safety: tests never call the paid Anthropic API, even if ANTHROPIC_API_KEY happens to be
set in the developer's environment. Tests that exercise Claude set a fake key and mock the client."""

import pytest

from indo_usa_mcp.config import settings


@pytest.fixture(autouse=True)
def _no_paid_llm(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "")
