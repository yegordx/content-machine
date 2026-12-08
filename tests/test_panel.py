"""Panel: a card goes out in the owner's hours, a button reply becomes a decision in the database."""

from datetime import UTC, datetime
from itertools import count
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import fuses, kv
from core.models import Decision, TelegramInbox, TelegramOutbox
from core.telegram import cards, panel
from core.telegram.outbox import send

OWNER = 1001
IN_HOURS = datetime(2026, 11, 26, 13, 0, tzinfo=UTC)  # 14:00 owner time
NIGHT = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)  # 04:00 owner time


class FakeBot:
    def __init__(self) -> None:
        self.ids = count(500)
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.answers: list[str] = []

    def send(self, chat_id: int, kind: str, text: str, buttons: list, media: list[str]) -> int:
        mid = next(self.ids)
        self.sent.append({"chat": chat_id, "kind": kind, "text": text, "buttons": buttons, "id": mid})
        return mid

    def edit(self, chat_id: int, message_id: int, text: str, buttons: list, is_media: bool) -> None:
        self.edits.append({"id": message_id, "text": text, "buttons": buttons})

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.answers.append(text)


updates = count(1)


def tap(mid: int, data: str, sender: int = OWNER) -> dict[str, Any]:
    return {
        "update_id": next(updates),
        "callback_query": {"id": "cb", "data": data, "message": {"message_id": mid, "chat": {"id": sender}}},
    }


def say(text: str, sender: int = OWNER) -> dict[str, Any]:
    return {"update_id": next(updates), "message": {"message_id": 9, "text": text, "chat": {"id": sender}}}


def labels(buttons: list) -> list[str]:
    return [b["text"] for row in buttons for b in row]


@pytest.fixture
def bot(s: Session) -> FakeBot:
    kv.put(s, "telegram_owner", {"chat_id": OWNER})
    return FakeBot()


def frame_card(s: Session, bot: FakeBot, at: datetime = IN_HOURS) -> TelegramOutbox:
    row = cards.card(s, "producer", ("asset", 42), "frame", "Frame Mila", at=at)
    panel.deliver(s, bot, at=at)
    s.refresh(row)
    return row


def test_card_waits_for_owner_hours(s: Session, bot: FakeBot) -> None:
    row = cards.card(s, "producer", ("asset", 42), "frame", "Frame", at=NIGHT)
    assert row.not_before == datetime(2026, 11, 26, 11, 0, tzinfo=UTC)  # 12:00 owner time
    assert panel.deliver(s, bot, at=NIGHT) == 0
    assert panel.deliver(s, bot, at=IN_HOURS) == 1
    assert labels(bot.sent[-1]["buttons"]) == ["👍", "👎"]
    assert cards.card(s, "producer", ("asset", 43), "frame", "Frame", at=IN_HOURS).not_before is None


def test_alert_goes_any_time(s: Session, bot: FakeBot) -> None:
    send(s, "core", "alert")
    assert panel.deliver(s, bot, at=NIGHT) == 1


def test_approve_becomes_decision(s: Session, bot: FakeBot) -> None:
    card = frame_card(s, bot)
    panel.take_updates(s, bot, [tap(card.message_id, cards.data("frame", "ok"))])
    d = s.scalars(select(Decision)).one()
    assert (d.subject_type, d.subject_id, d.gate, d.verdict) == ("asset", "42", "frame", "approve")
    inbox = s.scalars(select(TelegramInbox).where(TelegramInbox.action == "decision")).one()
    assert inbox.module == "producer" and inbox.payload == str(d.id)
    assert "✅ 👍" in bot.edits[-1]["text"] and labels(bot.edits[-1]["buttons"]) == ["↩️ Edit"]


def test_reject_shows_reasons_then_records_one(s: Session, bot: FakeBot) -> None:
    card = frame_card(s, bot)
    panel.take_updates(s, bot, [tap(card.message_id, cards.data("frame", "no"))])
    shown = labels(bot.edits[-1]["buttons"])
    assert "Hair" in shown and "Cuts" in shown and shown[-1] == "↩️ Back"
    assert s.scalars(select(Decision)).all() == []

    panel.take_updates(s, bot, [tap(card.message_id, cards.data("frame", "r", "frame.hair"))])
    d = s.scalars(select(Decision)).one()
    assert d.verdict == "reject" and d.reasons == ["frame.hair"]
    assert "❌ 👎: Hair" in bot.edits[-1]["text"]


def test_changed_mind_supersedes(s: Session, bot: FakeBot) -> None:
    card = frame_card(s, bot)
    panel.take_updates(s, bot, [tap(card.message_id, cards.data("frame", "ok"))])
    panel.take_updates(s, bot, [tap(card.message_id, cards.data("frame", "edit"))])
    assert labels(bot.edits[-1]["buttons"]) == ["👍", "👎"]
    panel.take_updates(s, bot, [tap(card.message_id, cards.data("frame", "r", "source.cuts"))])
    first, second = s.scalars(select(Decision).order_by(Decision.id)).all()
    assert second.supersedes_id == first.id and second.reasons == ["source.cuts"]


def test_other_reason_takes_text(s: Session, bot: FakeBot) -> None:
    row = cards.card(s, "brain", ("idea", 7), "idea", "Idea", extra=[("Later", "later")], at=IN_HOURS)
    panel.deliver(s, bot, at=IN_HOURS)
    s.refresh(row)
    panel.take_updates(s, bot, [tap(row.message_id, cards.data("idea", "r", "other"))])
    assert kv.get(s, "await_text")["code"] == "other"
    panel.take_updates(s, bot, [say("too similar to yesterday")])
    d = s.scalars(select(Decision)).one()
    assert d.reasons == ["other"] and d.text == "too similar to yesterday"
    assert kv.get(s, "await_text") is None


def test_custom_verdict_button(s: Session, bot: FakeBot) -> None:
    row = cards.card(s, "brain", ("idea", 8), "idea", "Idea", extra=[("Later", "later")], at=IN_HOURS)
    panel.deliver(s, bot, at=IN_HOURS)
    s.refresh(row)
    assert "Later" in labels(bot.sent[-1]["buttons"])
    panel.take_updates(s, bot, [tap(row.message_id, cards.data("idea", "v", "later"))])
    assert s.scalars(select(Decision)).one().verdict == "later"
    assert "Later" in bot.edits[-1]["text"]


def test_stranger_is_ignored(s: Session, bot: FakeBot) -> None:
    card = frame_card(s, bot)
    panel.take_updates(s, bot, [tap(card.message_id, cards.data("frame", "ok"), sender=666), say("/status", 666)])
    assert s.scalars(select(Decision)).all() == []
    assert s.scalars(select(TelegramInbox)).all() == []
    assert kv.get(s, "telegram_offset")["offset"] > 0


def test_same_update_is_not_processed_twice(s: Session, bot: FakeBot) -> None:
    card = frame_card(s, bot)
    u = tap(card.message_id, cards.data("frame", "ok"))
    panel.take_updates(s, bot, [u])
    panel.take_updates(s, bot, [u])
    assert len(s.scalars(select(Decision)).all()) == 1


def test_fuse_resume_button(s: Session, bot: FakeBot) -> None:
    fuses.pause(s, "producer", "test")
    alert = s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id.desc())).first()
    assert alert.buttons[0][0]["data"] == "f|resume|producer"
    panel.deliver(s, bot, at=IN_HOURS)
    panel.take_updates(s, bot, [tap(bot.sent[-1]["id"], "f|resume|producer")])
    assert fuses.paused(s, "producer") is None


def test_commands_and_daily_report(s: Session, bot: FakeBot) -> None:
    panel.take_updates(s, bot, [say("/status"), say("/pause brain"), say("hello")])
    panel.handle_core(s)
    texts = [r.text for r in s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id))]
    assert any(t.startswith("📋 Report") for t in texts)
    assert fuses.paused(s, "brain")
    assert any("Did not get that" in t for t in texts)

    evening = datetime(2026, 11, 26, 19, 45, tzinfo=UTC)  # 20:45 owner time
    assert panel.daily_report(s, evening)
    assert not panel.daily_report(s, evening)  # once a day
    assert not panel.daily_report(s, datetime(2026, 11, 26, 10, 0, tzinfo=UTC))


def test_stale_message_is_skipped(s: Session, bot: FakeBot) -> None:
    old = say("/status")
    old["message"]["date"] = 1_700_000_000  # year 2023
    panel.take_updates(s, bot, [old])
    assert s.scalars(select(TelegramInbox)).all() == []


def test_edit_not_modified_counts_as_delivered(s: Session, bot: FakeBot, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.telegram.api import TelegramError

    def same(*a: Any) -> None:
        raise TelegramError("editMessageText: Bad Request: message is not modified: specified new message content")

    monkeypatch.setattr(bot, "edit", same)
    row = send(s, "brain", "the same text", kind="edit", edit_message_id=777)
    panel.deliver(s, bot, at=IN_HOURS)
    s.refresh(row)
    assert row.status == "sent" and row.attempts == 0  # the previous attempt got through — not a failure
