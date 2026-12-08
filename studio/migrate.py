"""A character from its folder into the database: everything about a character lives in Characters/<Name>/.

The source is the YAML at the top of Characters/<Name>/card.md. The card → characters and character_versions (an edit
of the file is a new version at machine start, sync_characters); LoRA → loras and active_lora_id; canon → story_facts
only after the owner's "yes" on the canon card (the canon gate).
"""

import copy
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import events, status
from core.knowledge import knowledge
from core.models import Account, Character, CharacterVersion, Client, Decision, Lora, StoryFact, TelegramOutbox
from core.settings import ROOT
from core.telegram import cards

CHARACTERS = ROOT / "Characters"
ACTOR = "studio"


def front_matter(path: Path) -> dict[str, Any]:
    """YAML between the first two "---" lines of the card file."""
    text = path.read_text(encoding="utf-8-sig")
    if not text.startswith("---"):
        raise ValueError(f"{path}: the card does not start with YAML between --- lines")
    return yaml.safe_load(text.split("---", 2)[1]) or {}


def card_files(root: Path = CHARACTERS) -> list[Path]:
    return sorted(root.glob("*/card.md"))


def load_seed(slug: str, root: Path = CHARACTERS) -> dict[str, Any]:
    """A character card by id — from Characters/<Name>/card.md."""
    for f in card_files(root):
        data = front_matter(f)
        if data.get("id") == slug:
            return data
    raise LookupError(f"no character card {slug} in {root}")


def sync_characters(s: Session, root: Path = CHARACTERS) -> dict[str, int]:
    """At machine start: cards from folders go to the database. Changed — a new version; a new character — a record."""
    out = {"total": 0, "changed": 0}
    for f in card_files(root):
        data = front_matter(f)
        ch = s.get(Character, data["id"])
        before = (ch.version, ch.reference_images) if ch else None
        ch = import_character(s, data, source=f.relative_to(ROOT).as_posix())
        out["total"] += 1
        out["changed"] += int(before != (ch.version, ch.reference_images))
    return out


def owner_client(s: Session) -> Client:
    if c := s.scalar(select(Client).where(Client.kind == "owner").order_by(Client.id).limit(1)):
        return c
    c = Client(name="owner", kind="owner")
    s.add(c)
    s.flush()
    return c


def import_character(s: Session, seed: dict[str, Any], source: str = "Characters/*/card.md") -> Character:
    """Create or update a character. A new card is a new version; the same one changes nothing."""
    slug = seed["id"]
    card = copy.deepcopy(seed["card"])  # our own copy: a JSONB field must not share the object with the source
    ch = s.get(Character, slug)
    if ch is None:
        ch = Character(
            id=slug,
            client_id=owner_client(s).id,
            name=seed["name"],
            version=1,
            card=card,
            origin=seed.get("origin", "synthetic"),
            reference_images=seed.get("reference_images", []),
            status="active",
        )
        status.created(s, ch, ACTOR, "new character")
        _version(s, ch, f"new character from {source}")
    elif ch.card != card:
        ch.version += 1
        ch.card = card
        _version(s, ch, f"card updated from {source}")
    if seed.get("reference_images") is not None and ch.reference_images != seed["reference_images"]:
        ch.reference_images = list(seed["reference_images"])
    if lora_spec := seed.get("lora"):
        lora = _lora(s, ch, lora_spec)
        ch.active_lora_id = lora.id
    s.flush()
    return ch


def _version(s: Session, ch: Character, reason: str) -> None:
    s.add(CharacterVersion(character_id=ch.id, version=ch.version, card=ch.card, reason=reason, created_by=ACTOR))
    s.flush()


def _lora(s: Session, ch: Character, spec: dict[str, Any]) -> Lora:
    found = s.scalar(select(Lora).where(Lora.character_id == ch.id, Lora.file == spec["file"]))
    if found:
        return found
    lora = Lora(
        character_id=ch.id,
        base_model=spec["base_model"],
        trigger_word=spec.get("trigger_word", ""),
        file=spec["file"],
        params=spec.get("params", {}),
        status="ready",
    )
    return status.created(s, lora, ACTOR, "trained before import")


# ── Canon ────────────────────────────────────────────────────────────────────────────────────────────────────────


def canon_text(ch: Character, facts: list[dict[str, str]]) -> str:
    card = ch.card
    look, persona = card["look"], card["persona"]
    top = sorted(card.get("categories", {}).items(), key=lambda kv: -kv[1])[:6]
    names = knowledge().taxonomy.categories
    cats = ", ".join(f"{names.get(k, k).split(' —')[0].split(',')[0].lower()} {v:g}" for k, v in top)
    hair = look["hair"]
    lines = [
        f"🧬 {ch.name} — card v{ch.version} and canon",
        "",
        f"Look: {look['age']} years, {hair['length']} {hair['texture']} {hair['tone']} hair, bangs {hair['bangs']}, "
        f"{look['build']}, Monk {look['skin_monk']}, eyes {look['eyes']}.",
        f"Personality: {', '.join(persona['traits'][:4])}.",
        f"Caption voice: {persona['voice']}.",
        f"Categories: {cats}.",
        "",
        "Canon — facts the story does not break:",
        *[f"{i}. {f['fact']}" for i, f in enumerate(facts, 1)],
        "",
        '👍 — all correct, the canon is written to the database. 👎 → "Edit in text" — write what to change.',
    ]
    return "\n".join(lines)


def send_canon_card(s: Session, ch: Character, facts: list[dict[str, str]]) -> TelegramOutbox:
    return cards.card(s, ACTOR, ("character", ch.id), "canon", canon_text(ch, facts))


def apply_canon(s: Session, ch: Character, facts: list[dict[str, str]]) -> int:
    """By the owner's last decision: 👍 — write the canon (once). Returns the number of new facts."""
    d = s.scalar(
        select(Decision)
        .where(Decision.subject_type == "character", Decision.subject_id == ch.id, Decision.gate == "canon")
        .order_by(Decision.id.desc())
        .limit(1)
    )
    if d is None or d.verdict != "approve":
        return 0
    have = set(s.scalars(select(StoryFact.fact).where(StoryFact.character_id == ch.id, StoryFact.status == "active")))
    new = [f for f in facts if f["fact"] not in have]
    for f in new:
        status.created(
            s, StoryFact(character_id=ch.id, fact=f["fact"], kind=f["kind"]), ACTOR, f"canon, decision {d.id}"
        )
    if new:
        events.log(s, ACTOR, "info", "canon", f"{ch.name}: canon written, facts {len(new)}", {"decision_id": d.id})
    return len(new)


# ── Account ──────────────────────────────────────────────────────────────────────────────────────────────────────


def add_account(s: Session, ch: Character, channel: str, handle: str, state: str = "active") -> Account:
    """A character's account. Windows and time zone come from the channel type; warming up is on the owner, only active
    accounts get slots."""
    handle = handle.lstrip("@")
    kind = knowledge().channels[channel]
    if found := s.scalar(select(Account).where(Account.platform == kind.platform, Account.handle == handle)):
        return found
    windows = kind.default_windows
    acc = Account(
        character_id=ch.id,
        channel=channel,
        platform=kind.platform,
        handle=handle,
        url=f"https://www.tiktok.com/@{handle}" if kind.platform == "tiktok" else None,
        timezone=windows.timezone if windows else knowledge().settings.time.audience_tz_default,
        posting_windows=[{"start": w.start.strftime("%H:%M"), "end": w.end.strftime("%H:%M")} for w in windows.windows]
        if windows
        else [],
        posting="manual",
        status=state,
    )
    return status.created(s, acc, "owner", "account from the owner")


def set_quota(s: Session, ch: Character, channel: str, per_day: int) -> list[Account]:
    """Videos per day for the character's accounts on a channel (the owner's word)."""
    if per_day < 0:
        raise ValueError("the quota cannot be negative")
    accs = list(s.scalars(select(Account).where(Account.character_id == ch.id, Account.channel == channel)))
    for acc in accs:
        was, acc.quota_per_day = acc.quota_per_day, per_day
        events.log(s, ACTOR, "info", "quota", f"@{acc.handle}: videos per day {was} → {per_day}", {"account": acc.id})
    return accs
