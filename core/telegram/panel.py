"""The Telegram panel process: sends the queue, receives the owner's answers, writes decisions, sends the daily report.

Runs as the `panel` service in docker-compose.yml; on its own — python -m core.telegram.
The owner is the chat id from .env (TELEGRAM_OWNER_CHAT_ID) or from kv telegram_owner. The bot ignores everyone else.
"""

import re
import time
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from core import clock, events, fuses, heartbeat, kv, report
from core.db import session
from core.knowledge import knowledge
from core.models import Decision, TelegramInbox, TelegramOutbox
from core.settings import settings
from core.telegram import cards
from core.telegram.api import Bot, TelegramError
from core.telegram.outbox import send

URL_RE = re.compile(r"https?://\S+")
# command → addressed module; core commands are run by the panel itself
COMMANDS = {
    "start": "core",
    "help": "core",
    "status": "core",
    "pause": "core",
    "resume": "core",
    "posted": "distributor",
    "find": "researcher",
    "source": "researcher",
    "drop": "researcher",
    "ref": "researcher",
}
MODULES = ("researcher", "brain", "producer", "studio", "distributor", "analytics")
MAX_ATTEMPTS = 3
POLL_TIMEOUT = 5
STALE_S = 3600  # messages older than an hour (piled up while the panel was down) are not executed

HELP = (
    "Content machine panel.\n\n"
    "• Cards come in: 👍 or 👎 with a reason.\n"
    "• /status — today's report.\n"
    "• /pause <module>, /resume <module> — pause and resume a module.\n"
    "• /posted <link> — the post is live (if the machine did not find it by itself).\n"
    "• A TikTok or Instagram video link — analyzed out of turn and taken into account.\n"
    "• /find <query> — search TikTok and Instagram.\n"
    "• /source <handle or link> — follow a creator.\n"
    "• /ref <links, one per line> — profiles and videos of creators and AI influencers: their recent breakout "
    "videos go to analysis.\n"
    "• /drop <handle> — stop watching a competitor.\n"
    "• Many links at once — one per line in refs/links.txt; after a link you may write what caught you."
)


class BotLike(Protocol):
    def send(self, chat_id: int, kind: str, text: str, buttons: list, media: list[str]) -> int: ...
    def edit(self, chat_id: int, message_id: int, text: str, buttons: list, is_media: bool) -> None: ...
    def answer_callback(self, callback_id: str, text: str = "") -> None: ...


def owner_id(s: Session) -> int | None:
    if settings().telegram_owner_chat_id:
        return settings().telegram_owner_chat_id
    v = kv.get(s, "telegram_owner")
    return v["chat_id"] if v else None


def _is_media(row: TelegramOutbox | None) -> bool:
    return bool(row and row.kind in ("photo", "video"))


# ── Sending ──────────────────────────────────────────────────────────────────────────────────────────────────────


def deliver(s: Session, bot: BotLike, at: datetime | None = None, limit: int = 20) -> int:
    """Send the messages that are due. Each one is marked at once, so a restart does not send it twice."""
    owner = owner_id(s)
    if owner is None:
        return 0
    at = at or clock.now()
    due = s.scalars(
        select(TelegramOutbox)
        .where(
            TelegramOutbox.status == "pending",
            or_(TelegramOutbox.not_before.is_(None), TelegramOutbox.not_before <= at),
        )
        .order_by(TelegramOutbox.id)
        .limit(limit)
    ).all()
    sent = 0
    for msg in due:
        chat = msg.chat_id or owner
        try:
            if msg.kind == "edit":
                original = s.scalar(select(TelegramOutbox).where(TelegramOutbox.message_id == msg.edit_message_id))
                bot.edit(chat, msg.edit_message_id, msg.text, msg.buttons, _is_media(original))
            else:
                msg.message_id = bot.send(chat, msg.kind, msg.text, msg.buttons, msg.media)
            msg.status, msg.sent_at = "sent", at
            sent += 1
        except (TelegramError, OSError) as e:
            if msg.kind == "edit" and "message is not modified" in str(e):
                # the text is already this: the last try arrived, the answer got lost
                msg.status, msg.sent_at = "sent", at
                s.commit()
                continue
            msg.attempts += 1
            msg.error = str(e)[:500]
            if msg.attempts >= MAX_ATTEMPTS:
                msg.status = "failed"
                # not as an alert: the alert would go the same broken way
                events.log(s, "core", "warning", "telegram_send", f"message {msg.id} not sent: {e}")
        s.commit()
    return sent


# ── Receiving ────────────────────────────────────────────────────────────────────────────────────────────────────


def sender_id(update: dict[str, Any]) -> int | None:
    if cb := update.get("callback_query"):
        return ((cb.get("message") or {}).get("chat") or {}).get("id") or (cb.get("from") or {}).get("id")
    msg = update.get("message") or {}
    return (msg.get("chat") or {}).get("id") or (msg.get("from") or {}).get("id")


def take_updates(s: Session, bot: BotLike, updates: list[dict[str, Any]]) -> None:
    owner = owner_id(s)
    for u in updates:
        sender = sender_id(u)
        text = ((u.get("message") or {}).get("text") or "").strip()
        if owner is None and text.startswith("/start"):
            owner = sender
            kv.put(s, "telegram_owner", {"chat_id": owner})
        cb = u.get("callback_query")
        if sender != owner:
            events.log(
                s, "core", "warning", "telegram_stranger", "a message not from the owner", {"update_id": u["update_id"]}
            )
            if cb:
                _answer(bot, cb)
        elif s.scalar(select(TelegramInbox.id).where(TelegramInbox.update_id == u["update_id"])) is None:
            if cb:
                _callback(s, bot, u, cb, owner)
            else:
                _message(s, bot, u, owner)
        kv.put(s, "telegram_offset", {"offset": u["update_id"] + 1})
        s.flush()


def _answer(bot: BotLike, cb: dict[str, Any], text: str = "") -> None:
    try:
        bot.answer_callback(cb["id"], text)
    except TelegramError:
        pass


def _card_of(s: Session, message_id: int) -> TelegramOutbox | None:
    return s.scalar(
        select(TelegramOutbox)
        .where(TelegramOutbox.message_id == message_id, TelegramOutbox.subject_type.is_not(None))
        .order_by(TelegramOutbox.id.desc())
        .limit(1)
    )


def _callback(s: Session, bot: BotLike, u: dict[str, Any], cb: dict[str, Any], owner: int) -> None:
    raw = cb.get("data") or ""
    mid = (cb.get("message") or {}).get("message_id")
    if raw.startswith("f|resume|"):
        module = raw.split("|")[2]
        fuses.resume(s, module)
        _answer(bot, cb, f"{module} works again")
        return
    if not (parsed := cards.parse(raw)):
        module, _, rest = raw.partition("|")
        action, _, payload = rest.partition("|")
        s.add(
            TelegramInbox(
                update_id=u["update_id"],
                kind="callback",
                module=module or "core",
                action=action,
                payload=payload,
                message_id=mid,
            )
        )
        _answer(bot, cb, "Accepted")
        return
    gate, action, arg = parsed
    card = _card_of(s, mid) if mid else None
    if card is None:
        _answer(bot, cb, "Card not found")
        return
    if action == cards.REJECT:
        bot.edit(owner, mid, card.text, cards.reason_buttons(gate), _is_media(card))
        _answer(bot, cb)
    elif action in ("back", "edit"):
        bot.edit(owner, mid, card.text, card.buttons, _is_media(card))
        _answer(bot, cb)
    elif action == cards.APPROVE:
        decide(s, bot, u["update_id"], card, gate, "approve", owner=owner)
        _answer(bot, cb, "👍 saved")
    elif action == "r" and arg.split(".")[-1] == "other":
        kv.put(s, "await_text", {"outbox_id": card.id, "gate": gate, "code": arg})
        bot.edit(owner, mid, card.text + "\n\n✍️ Write the reason in one message", [], _is_media(card))
        _answer(bot, cb)
    elif action == "r":
        decide(s, bot, u["update_id"], card, gate, "reject", [arg], owner=owner)
        _answer(bot, cb, "👎 saved")
    elif action == "v":
        decide(s, bot, u["update_id"], card, gate, arg, owner=owner)
        _answer(bot, cb, "Saved")


def decide(
    s: Session,
    bot: BotLike,
    update_id: int,
    card: TelegramOutbox,
    gate: str,
    verdict: str,
    reasons: list[str] | None = None,
    text: str | None = None,
    *,
    owner: int,
    kind: str = "callback",
) -> Decision:
    """Owner's decision → decisions; the owning module gets an inbox row; the card shows the result."""
    reasons = reasons or []
    prev = s.scalar(
        select(Decision)
        .where(
            Decision.subject_type == card.subject_type, Decision.subject_id == card.subject_id, Decision.gate == gate
        )
        .order_by(Decision.id.desc())
        .limit(1)
    )
    d = Decision(
        subject_type=card.subject_type,
        subject_id=card.subject_id,
        gate=gate,
        verdict=verdict,
        reasons=reasons,
        text=text,
        message_id=card.message_id,
        supersedes_id=prev.id if prev else None,
    )
    s.add(d)
    s.flush()
    s.add(
        TelegramInbox(
            update_id=update_id,
            kind=kind,
            module=card.module,
            action="decision",
            payload=str(d.id),
            subject_type=card.subject_type,
            subject_id=card.subject_id,
            message_id=card.message_id,
        )
    )
    labels = [cards.reason_label(gate, c) for c in reasons]
    if verdict not in cards.VERDICT_LABELS:
        labels = [b["text"] for row in card.buttons for b in row if b["data"] == cards.data(gate, "v", verdict)]
    bot.edit(
        owner,
        card.message_id,
        cards.decided_text(card.text, verdict, labels, text),
        cards.edit_buttons(gate),
        _is_media(card),
    )
    s.flush()
    return d


def _message(s: Session, bot: BotLike, u: dict[str, Any], owner: int) -> None:
    msg = u["message"]
    text = (msg.get("text") or msg.get("caption") or "").strip()
    mid = msg.get("message_id")
    if (sent := msg.get("date")) and clock.now().timestamp() - sent > STALE_S:
        events.log(s, "core", "info", "telegram_stale", "an old message skipped", {"update_id": u["update_id"]})
        return
    waiting = kv.get(s, "await_text")
    if waiting and text and not text.startswith("/"):
        card = s.get(TelegramOutbox, waiting["outbox_id"])
        kv.delete(s, "await_text")
        if card:
            decide(
                s,
                bot,
                u["update_id"],
                card,
                waiting["gate"],
                "reject",
                [waiting["code"]],
                text,
                owner=owner,
                kind="message",
            )
            send(s, "core", "Reason saved.")
            return
    replied = (msg.get("reply_to_message") or {}).get("message_id")
    card = _card_of(s, replied) if replied and text and not text.startswith("/") else None
    if card is not None and card.subject_type == "idea":  # a reply to an idea card — an edit in words
        inbox = TelegramInbox(
            update_id=u["update_id"], kind="message", module="brain", action="idea_edit", payload=text,
            subject_type="idea", subject_id=card.subject_id,
        )  # fmt: skip
    elif text.startswith("/"):
        cmd, _, arg = text[1:].partition(" ")
        cmd = cmd.split("@")[0].lower()
        inbox = TelegramInbox(
            update_id=u["update_id"], kind="message", module=COMMANDS.get(cmd, "core"), action=cmd, payload=arg.strip()
        )
    elif urls := URL_RE.findall(text):
        inbox = TelegramInbox(
            update_id=u["update_id"], kind="message", module="researcher", action="link", payload="\n".join(urls)
        )
    else:
        inbox = TelegramInbox(update_id=u["update_id"], kind="message", module="core", action="text", payload=text)
    inbox.message_id = mid
    s.add(inbox)


# ── Core commands and the report ─────────────────────────────────────────────────────────────────────────────────


def handle_core(s: Session) -> None:
    for item in s.scalars(
        select(TelegramInbox)
        .where(TelegramInbox.module == "core", TelegramInbox.handled.is_(False))
        .order_by(TelegramInbox.id)
    ):
        arg = item.payload.strip().lower()
        if item.action in ("start", "help"):
            send(s, "core", HELP)
        elif item.action == "status":
            send(s, "core", report.daily(s))
        elif item.action in ("pause", "resume") and arg in MODULES:
            if item.action == "pause":
                fuses.pause(s, arg, "paused by the owner's command")
            else:
                fuses.resume(s, arg)
                send(s, "core", f"{arg} works again.")
        elif item.action in ("pause", "resume"):
            send(s, "core", f"Modules: {', '.join(MODULES)}. Example: /{item.action} producer")
        elif item.kind == "message":
            send(s, "core", "Did not get that. Commands — /help.")
        item.handled = True
    s.flush()


def daily_report(s: Session, at: datetime | None = None) -> bool:
    """The report once a day at time.daily_report_at in the owner's time zone."""
    at = at or clock.now()
    local = clock.local(at)
    if local.time() < knowledge().settings.time.daily_report_at or not clock.in_owner_hours(at):
        return False
    today = local.date().isoformat()
    if (kv.get(s, "report:daily") or {}).get("date") == today:
        return False
    send(s, "core", report.daily(s, at))
    kv.put(s, "report:daily", {"date": today})
    return True


def run() -> None:
    if not settings().telegram_bot_token:
        # one clear line and a clean exit (docker: restart on-failure) instead of a restart loop with a traceback
        print("Panel is off: TELEGRAM_BOT_TOKEN is not set in .env (docs/keys.md). Add it, then: docker compose up -d")
        return
    bot = Bot(settings().telegram_bot_token)
    print("Telegram panel started", flush=True)
    while True:
        heartbeat.beat("panel")
        try:
            with session() as s:
                deliver(s, bot)
                offset = (kv.get(s, "telegram_offset") or {}).get("offset")
            updates = bot.updates(offset, POLL_TIMEOUT)
            with session() as s:
                take_updates(s, bot, updates)
                handle_core(s)
                daily_report(s)
        except Exception as e:  # noqa: BLE001 — the panel must not crash; the error goes to the log
            print(f"Panel error: {e}", flush=True)
            try:
                with session() as s:
                    events.log(s, "core", "warning", "telegram_panel", str(e)[:1000])
            except Exception:  # noqa: BLE001 — database unavailable
                pass
            time.sleep(10)
