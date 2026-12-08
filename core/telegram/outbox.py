"""Outgoing messages: modules write to telegram_outbox, the panel sends.

Cards (card=True) may wait for the owner's hours — the not_before field. Alerts and notices go at once.
"""

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from core import clock
from core.models import TelegramOutbox


def send(
    s: Session,
    module: str,
    text: str,
    *,
    kind: str = "text",
    media: list[str] | None = None,
    buttons: list[list[dict[str, str]]] | None = None,
    subject: tuple[str, str | int] | None = None,
    card: bool = False,
    chat_id: int | None = None,
    edit_message_id: int | None = None,
    at: datetime | None = None,
) -> TelegramOutbox:
    not_before = None
    if card and not cards_anytime():
        at = at or clock.now()
        start = clock.next_owner_window(at)
        not_before = start if start > at else None
    row = TelegramOutbox(
        module=module,
        kind=kind,
        text=text,
        media=list(media or []),
        buttons=list(buttons or []),
        subject_type=subject[0] if subject else None,
        subject_id=str(subject[1]) if subject else None,
        chat_id=chat_id,
        edit_message_id=edit_message_id,
        not_before=not_before,
    )
    s.add(row)
    s.flush()
    return row


def cards_anytime() -> bool:
    """`telegram.cards_anytime` in settings: cards go out as soon as they are ready, at any hour."""
    from core.knowledge import knowledge

    return bool(knowledge().settings.time.model_extra.get("cards_anytime"))


def release(s: Session, at: datetime | None = None) -> int:
    """Cards waiting for the owner's hours — send them now."""
    from sqlalchemy import select

    at = at or clock.now()
    rows = s.scalars(
        select(TelegramOutbox).where(TelegramOutbox.status == "pending", TelegramOutbox.not_before > at)
    ).all()
    for r in rows:
        r.not_before = None
    s.flush()
    return len(rows)


def button(text: str, data: str) -> dict[str, Any]:
    """A card button. data — up to 64 bytes (a Telegram limit)."""
    if len(data.encode("utf-8")) > 64:
        raise ValueError(f"button data longer than 64 bytes: {data!r}")
    return {"text": text, "data": data}
