"""Event log. Errors and everything with notify=True go to the owner as an alert — at once, regardless of hours."""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from core import clock, kv
from core.models import Event
from core.telegram.outbox import send

ICONS = {"info": "ℹ️", "warning": "⚠️", "error": "🛑"}


def log(
    s: Session,
    module: str,
    level: str,
    kind: str,
    text: str,
    data: dict[str, Any] | None = None,
    notify: bool | None = None,
    buttons: list[list[dict[str, str]]] | None = None,
) -> Event:
    event = Event(module=module, level=level, kind=kind, text=text, data=data or {})
    s.add(event)
    if notify or (notify is None and level == "error"):  # an explicit notify=False silences an error too (alert_once)
        send(s, module, f"{ICONS.get(level, '')} {module}: {text}", buttons=buttons)
    s.flush()
    return event


def alert_once(
    s: Session,
    key: str,
    module: str,
    text: str,
    *,
    every_hours: float = 6,
    level: str = "warning",
    data: dict[str, Any] | None = None,
    at: datetime | None = None,
) -> bool:
    """An alert at most once per every_hours for one key — so a repeating failure does not flood the chat.
    The event is always written; True — the alert was sent."""
    at = at or clock.now()
    last = kv.get(s, f"alert:{key}", lock=True)
    due = not last or at - datetime.fromisoformat(last["at"]) >= timedelta(hours=every_hours)
    log(s, module, level, key.split(":")[0], text, data, notify=due)
    if due:
        kv.put(s, f"alert:{key}", {"at": at.isoformat()})
    return due
