"""Gemini keys: the Researcher may have its own — GEMINI_API_KEY_RESEARCHER; otherwise it uses the main key."""

import pytest

from core import settings as st


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    for k in ("GEMINI_API_KEY", "GEMINI_API_KEY_BACKUP", "GEMINI_API_KEY_RESEARCHER"):
        monkeypatch.delenv(k, raising=False)
    st.settings.cache_clear()  # after the test the real settings are rebuilt from .env
    return monkeypatch


def fresh(monkeypatch: pytest.MonkeyPatch) -> st.Settings:
    s = st.Settings(_env_file=None)
    monkeypatch.setattr(st, "settings", lambda: s)
    return s


def test_explicit_researcher_key_wins(env: pytest.MonkeyPatch) -> None:
    env.setenv("GEMINI_API_KEY", "main")
    env.setenv("GEMINI_API_KEY_RESEARCHER", "own")
    fresh(env)
    assert st.gemini_key("researcher") == "own"


def test_without_own_key_researcher_falls_back_to_main(env: pytest.MonkeyPatch) -> None:
    env.setenv("GEMINI_API_KEY", "main")
    fresh(env)
    assert st.gemini_key("researcher") == "main"
