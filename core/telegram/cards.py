"""Cards for the owner: a subject, a gate, 👍 and 👎 buttons with reasons from reasons.yaml; the answer is a decision.

Button data: "c|<gate>|<action>|<argument>" — up to 64 bytes. The card's subject is taken from the outbox row by the
message id, so it is not put into the button.
"""

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from core.knowledge import knowledge
from core.models import TelegramOutbox
from core.telegram.outbox import button, send

APPROVE, REJECT = "ok", "no"
VERDICT_LABELS = {"approve": "✅ 👍", "reject": "❌ 👎"}


def data(gate: str, action: str, arg: str = "") -> str:
    return "|".join(["c", gate, action, arg]).rstrip("|")


def parse(raw: str) -> tuple[str, str, str] | None:
    parts = raw.split("|")
    if len(parts) < 3 or parts[0] != "c":
        return None
    return parts[1], parts[2], parts[3] if len(parts) > 3 else ""


def main_buttons(gate: str, extra: list[tuple[str, str]] | None = None) -> list[list[dict[str, str]]]:
    """👍 and 👎, below them the module's own buttons: (label, verdict), e.g. ("Later", later)."""
    rows = [[button("👍", data(gate, APPROVE)), button("👎", data(gate, REJECT))]]
    extra = extra or []
    for i in range(0, len(extra), 2):
        rows.append([button(label, data(gate, "v", verdict)) for label, verdict in extra[i : i + 2]])
    return rows


def reason_buttons(gate: str, per_row: int = 3) -> list[list[dict[str, str]]]:
    """Gate reasons; the frame gate has two groups: a frame reason and a source reason."""
    items = knowledge().reasons.flat(gate)
    rows: list[list[dict[str, str]]] = []
    group: str | None = None
    row: list[dict[str, str]] = []
    for code, (label, g) in items.items():
        if g != group and row:
            rows.append(row)
            row = []
        group = g
        row.append(button(label, data(gate, "r", code)))
        if len(row) == per_row:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([button("↩️ Back", data(gate, "back"))])
    return rows


def reason_label(gate: str, code: str) -> str:
    return knowledge().reasons.flat(gate).get(code, (code, None))[0]


def card(
    s: Session,
    module: str,
    subject: tuple[str, str | int],
    gate: str,
    text: str,
    *,
    kind: str = "text",
    media: list[str] | None = None,
    extra: list[tuple[str, str]] | None = None,
    at: datetime | None = None,
    now: bool = False,
) -> TelegramOutbox:
    """A card with the owner's decision. Waits for the owner's hours; now=True — at once."""
    if gate not in knowledge().reasons.gates:
        raise ValueError(f"no gate {gate} in reasons.yaml")
    buttons = main_buttons(gate, extra)
    return send(s, module, text, kind=kind, media=media, buttons=buttons, subject=subject, card=not now, at=at)


def decided_text(original: str, verdict: str, labels: list[str], note: str | None) -> str:
    mark = VERDICT_LABELS.get(verdict, f"☑️ {verdict}")
    tail = ": " + ", ".join(labels) if labels else ""
    if note:
        tail += f" — {note}"
    return f"{original}\n\n{mark}{tail}"


def edit_buttons(gate: str) -> list[list[dict[str, Any]]]:
    return [[button("↩️ Edit", data(gate, "edit"))]]
