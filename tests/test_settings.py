"""Gemini keys: the Researcher may have its own — GEMINI_API_KEY_RESEARCHER; otherwise it uses the main key."""

import pytest

from core import settings as st


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    for k in ("GEMINI_API_KEY", "GEMINI_API_KEY_RESEARCHER"):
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


def test_check_lists_keys_without_values(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.__main__ as cli

    s = st.Settings(_env_file=None, gemini_api_key="secret-value", telegram_bot_token="")
    monkeypatch.setattr(st, "settings", lambda: s)
    out = "\n".join(cli.keys())
    assert "GEMINI_API_KEY" in out and "secret-value" not in out
    assert "TELEGRAM_BOT_TOKEN           missing — no Telegram panel" in out


def test_panel_without_token_says_so_and_stops(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from core.telegram import panel

    s = st.Settings(_env_file=None, telegram_bot_token="")
    monkeypatch.setattr(panel, "settings", lambda: s)
    panel.run()  # returns at once instead of raising and restarting
    assert "TELEGRAM_BOT_TOKEN is not set" in capsys.readouterr().out
