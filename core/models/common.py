"""Shared entities: decisions, costs, events, status_log, telegram_*, kv, knowledge_docs, vectors."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, ForeignKey, Index, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from core.models.base import Base, choice, created, jdict, jlist, updated


class Decision(Base):
    """An owner's decision — a training label. Append only; a change of mind is a new row with supersedes_id."""

    __tablename__ = "decisions"
    __table_args__ = (Index("ix_decisions_subject", "subject_type", "subject_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    subject_type: Mapped[str] = mapped_column(String(20))  # idea, asset, dataset, trend, publication …
    subject_id: Mapped[str] = mapped_column(String(64))
    gate: Mapped[str] = mapped_column(String(30))  # gate or button
    verdict: Mapped[str] = mapped_column(String(20))  # approve, reject, skip, later …
    reasons: Mapped[list[Any]] = jlist()  # codes from reasons.yaml
    text: Mapped[str | None] = mapped_column(Text)
    message_id: Mapped[int | None]
    supersedes_id: Mapped[int | None] = mapped_column(ForeignKey("decisions.id"))
    created_at: Mapped[datetime] = created()


class Cost(Base):
    """Cost log: every paid external call. Append only."""

    __tablename__ = "costs"
    __table_args__ = (
        Index("ix_costs_module_at", "module", "created_at"),
        Index("ix_costs_service_at", "service", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    module: Mapped[str] = mapped_column(String(20))
    service: Mapped[str] = mapped_column(String(30))
    units: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    unit: Mapped[str] = mapped_column(String(20), default="")  # requests, images, video seconds …
    usd: Mapped[Decimal] = mapped_column(default=0)
    character_id: Mapped[str | None] = mapped_column(ForeignKey("characters.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    step_id: Mapped[int | None] = mapped_column(ForeignKey("job_steps.id"))
    exemplar_id: Mapped[int | None] = mapped_column(ForeignKey("exemplars.id", ondelete="SET NULL"))
    meta: Mapped[dict[str, Any]] = jdict()
    created_at: Mapped[datetime] = created()


class Event(Base):
    """Event and error log of all modules."""

    __tablename__ = "events"
    __table_args__ = (
        choice("level", "info", "warning", "error"),
        Index("ix_events_module_at", "module", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    module: Mapped[str] = mapped_column(String(20))
    level: Mapped[str] = mapped_column(String(10), default="info")
    kind: Mapped[str] = mapped_column(String(60))
    text: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = jdict()
    created_at: Mapped[datetime] = created()


class StatusLog(Base):
    """A status transition. Written in the same transaction as the change (core.status)."""

    __tablename__ = "status_log"
    __table_args__ = (Index("ix_status_log_entity", "entity", "entity_id", "at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[str] = mapped_column(String(64))
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20))
    actor: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = created()


class TelegramOutbox(Base):
    """Outgoing: modules write here, the panel sends. Cards may wait for the owner's hours, alerts never do."""

    __tablename__ = "telegram_outbox"
    __table_args__ = (
        choice("status", "pending", "sent", "failed", "cancelled"),
        Index("ix_telegram_outbox_due", "status", "not_before"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    module: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(10), default="text")  # text, photo, video, album, edit
    chat_id: Mapped[int | None]  # empty — the owner
    text: Mapped[str] = mapped_column(Text, default="")
    media: Mapped[list[Any]] = jlist()  # file paths
    buttons: Mapped[list[Any]] = jlist()  # [[{text, data}, …], …]
    subject_type: Mapped[str | None] = mapped_column(String(20))
    subject_id: Mapped[str | None] = mapped_column(String(64))
    edit_message_id: Mapped[int | None]
    not_before: Mapped[datetime | None]  # do not send earlier (owner's hours)
    status: Mapped[str] = mapped_column(String(10), default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None]
    message_id: Mapped[int | None]
    created_at: Mapped[datetime] = created()


class TelegramInbox(Base):
    """Incoming: owner's messages and button presses. The addressed module takes its rows."""

    __tablename__ = "telegram_inbox"
    __table_args__ = (Index("ix_telegram_inbox_queue", "module", "handled"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    update_id: Mapped[int] = mapped_column(unique=True)
    kind: Mapped[str] = mapped_column(String(10))  # message, callback
    module: Mapped[str] = mapped_column(String(20))  # addressee
    action: Mapped[str] = mapped_column(String(60), default="")
    payload: Mapped[str] = mapped_column(Text, default="")
    subject_type: Mapped[str | None] = mapped_column(String(20))
    subject_id: Mapped[str | None] = mapped_column(String(64))
    message_id: Mapped[int | None]
    handled: Mapped[bool] = mapped_column(Boolean, default=False)
    result: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created()


class KV(Base):
    """Small working settings: chat id, module pauses, heartbeats."""

    __tablename__ = "kv"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict[str, Any]] = jdict()
    updated_at: Mapped[datetime] = updated()


class KnowledgeDoc(Base):
    """A copy of knowledge from git: every file version is a row, records point to it."""

    __tablename__ = "knowledge_docs"
    path: Mapped[str] = mapped_column(String(200), primary_key=True)
    version: Mapped[str] = mapped_column(String(20), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    content: Mapped[dict[str, Any]] = jdict()
    loaded_at: Mapped[datetime] = created()


class _Embedding:
    """A vector without a fixed dimension: every model has its own (partial, by model) index."""

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_type: Mapped[str] = mapped_column(String(20))
    subject_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(60))
    vector: Mapped[Any] = mapped_column(Vector())
    created_at: Mapped[datetime] = created()


class EmbVisual(_Embedding, Base):
    """Visual vectors: cover, keyframes, face, reference photos."""

    __tablename__ = "emb_visual"
    __table_args__ = (UniqueConstraint("subject_type", "subject_id", "kind", "model"),)


class EmbText(_Embedding, Base):
    """Semantic vectors: exemplar meaning, trend, character, events, ideas."""

    __tablename__ = "emb_text"
    __table_args__ = (UniqueConstraint("subject_type", "subject_id", "kind", "model"),)
