"""Characters and channels: clients, characters, character_versions, story_*, datasets, loras, accounts."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from core.models.base import Base, choice, created, jdict, jlist, status, status_check, updated


class Client(Base):
    """Whose characters these are. A single record — the owner."""

    __tablename__ = "clients"
    __table_args__ = (choice("kind", "owner", "customer"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20), default="owner")
    telegram_chat_id: Mapped[int | None]
    limits: Mapped[dict[str, Any]] = jdict()
    created_at: Mapped[datetime] = created()


class Character(Base):
    """A character. The card lives here; every change is a character_versions row."""

    __tablename__ = "characters"
    __table_args__ = (status_check("characters"), choice("origin", "synthetic", "real_with_consent"))
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # slug: mila
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(default=1)
    card: Mapped[dict[str, Any]] = jdict()
    origin: Mapped[str] = mapped_column(String(20), default="synthetic")
    consent_doc: Mapped[str | None] = mapped_column(Text)
    active_lora_id: Mapped[int | None] = mapped_column(ForeignKey("loras.id", use_alter=True))
    reference_images: Mapped[list[Any]] = jlist()
    status: Mapped[str] = status("characters", "intake")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()


class CharacterVersion(Base):
    """Card version log — append only."""

    __tablename__ = "character_versions"
    __table_args__ = (UniqueConstraint("character_id", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    version: Mapped[int]
    card: Mapped[dict[str, Any]] = jdict()
    reason: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = created()


class StoryFact(Base):
    """Canon: facts the story does not break. New facts are approved by the owner."""

    __tablename__ = "story_facts"
    __table_args__ = (status_check("story_facts"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    fact: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(40))  # city, job, close people, pet, tastes
    since: Mapped[date | None]
    source_event_id: Mapped[int | None] = mapped_column(ForeignKey("story_events.id", use_alter=True))
    status: Mapped[str] = status("story_facts", "active")
    created_at: Mapped[datetime] = created()


class StoryArc(Base):
    """A story line — a plot over several days."""

    __tablename__ = "story_arcs"
    __table_args__ = (status_check("story_arcs"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    title: Mapped[str] = mapped_column(Text)
    starts_on: Mapped[date]
    ends_on: Mapped[date]
    status: Mapped[str] = status("story_arcs", "planned")
    created_at: Mapped[datetime] = created()


class StoryEvent(Base):
    """A story event: a day of the character."""

    __tablename__ = "story_events"
    __table_args__ = (status_check("story_events"), choice("tier", "free", "paid"))
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    arc_id: Mapped[int | None] = mapped_column(ForeignKey("story_arcs.id"))
    starts_on: Mapped[date]
    ends_on: Mapped[date]
    kind: Mapped[str] = mapped_column(String(20))  # place, activity, mood, event, look
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[dict[str, Any]] = jdict()  # location, clothes, weather
    tier: Mapped[str] = mapped_column(String(10), default="free")
    status: Mapped[str] = status("story_events", "planned")
    created_at: Mapped[datetime] = created()


class Dataset(Base):
    """The character's dataset; images live in assets (kind dataset_image)."""

    __tablename__ = "datasets"
    __table_args__ = (status_check("datasets"), UniqueConstraint("character_id", "version"))
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    version: Mapped[int]
    prompt_version: Mapped[str] = mapped_column(String(40), default="")
    generators: Mapped[list[Any]] = jlist()
    generated: Mapped[int] = mapped_column(default=0)
    approved: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = status("datasets", "generating")
    created_at: Mapped[datetime] = created()


class Lora(Base):
    """The character's LoRA. external_task_id is written before waiting for training."""

    __tablename__ = "loras"
    __table_args__ = (status_check("loras"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    dataset_id: Mapped[int | None] = mapped_column(ForeignKey("datasets.id"))
    base_model: Mapped[str] = mapped_column(String(60))
    trigger_word: Mapped[str] = mapped_column(String(60), default="")
    params: Mapped[dict[str, Any]] = jdict()  # rank, steps, LR, version
    file: Mapped[str | None] = mapped_column(Text)
    checkpoints: Mapped[list[Any]] = jlist()  # steps with a likeness measurement
    chosen_step: Mapped[int | None]
    external_task_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    cost_usd: Mapped[Decimal] = mapped_column(default=0)
    status: Mapped[str] = status("loras", "queued")
    created_at: Mapped[datetime] = created()


class Account(Base):
    """A channel of one character. Only active accounts get slots; warming up is up to the owner."""

    __tablename__ = "accounts"
    __table_args__ = (
        status_check("accounts"),
        choice("posting", "manual", "bot"),
        UniqueConstraint("platform", "handle"),
        Index("ix_accounts_character_channel", "character_id", "channel"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"))
    channel: Mapped[str] = mapped_column(String(30))  # channel type: tiktok, instagram …
    platform: Mapped[str] = mapped_column(String(30))  # network: tiktok, instagram, telegram …
    handle: Mapped[str] = mapped_column(String(100))
    url: Mapped[str | None] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(String(40))
    posting_windows: Mapped[list[Any]] = jlist()  # [{start, end}] in the audience's time zone
    quota_per_day: Mapped[int | None]  # empty — from the channel type
    posting: Mapped[str] = mapped_column(String(10), default="manual")
    meta: Mapped[dict[str, Any]] = jdict()
    status: Mapped[str] = status("accounts", "planned")
    created_at: Mapped[datetime] = created()
