"""Brain: matches, ideas, plan_slots, model_versions."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import Boolean, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from core.models.base import Base, choice, created, jdict, status, status_check


class ModelVersion(Base):
    """A version of the matching model: weights, accuracy on the held-out part, enabled or not."""

    __tablename__ = "model_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))  # value_weights
    target: Mapped[str] = mapped_column(String(30), default="posted")
    trained_at: Mapped[datetime] = created()
    sample_size: Mapped[int] = mapped_column(default=0)
    metrics: Mapped[dict[str, Any]] = jdict()
    params: Mapped[dict[str, Any]] = jdict()
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    rolled_back_at: Mapped[datetime | None]


class Match(Base):
    """Ranking cache: character × trend × exemplar × recipe × platform. Overwritten on every calculation."""

    __tablename__ = "matches"
    __table_args__ = (
        UniqueConstraint(
            "character_id",
            "trend_id",
            "exemplar_id",
            "recipe_id",
            "platform",
            name="uq_matches_key",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_matches_rank", "character_id", "platform", "value"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"))
    trend_id: Mapped[int | None] = mapped_column(ForeignKey("trends.id", ondelete="CASCADE"))
    exemplar_id: Mapped[int | None] = mapped_column(ForeignKey("exemplars.id", ondelete="CASCADE"))
    recipe_id: Mapped[str] = mapped_column(String(40))
    platform: Mapped[str] = mapped_column(String(20))
    factors: Mapped[dict[str, Any]] = jdict()
    value: Mapped[float] = mapped_column(Float, default=0.0)
    model_version: Mapped[int | None] = mapped_column(ForeignKey("model_versions.id"))
    computed_at: Mapped[datetime] = created()


class Idea(Base):
    """A post idea. The production outcome lives in the job, whether it was posted — in the publication."""

    __tablename__ = "ideas"
    __table_args__ = (status_check("ideas"), choice("origin", "trend", "story", "owner", "creative"))
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    platform: Mapped[str] = mapped_column(String(20))
    origin: Mapped[str] = mapped_column(String(10), default="trend")
    trend_id: Mapped[int | None] = mapped_column(ForeignKey("trends.id"), index=True)
    exemplar_id: Mapped[int | None] = mapped_column(ForeignKey("exemplars.id"), index=True)
    story_event_id: Mapped[int | None] = mapped_column(ForeignKey("story_events.id"))
    format_id: Mapped[str | None] = mapped_column(ForeignKey("formats.id"), index=True)  # 12-director.md, 7.1
    recipe_id: Mapped[str] = mapped_column(String(40))
    recipe_version: Mapped[str] = mapped_column(String(20))  # version hash in knowledge_docs
    card_version: Mapped[int]
    content: Mapped[dict[str, Any]] = jdict()
    score_snapshot: Mapped[dict[str, Any]] = jdict()
    llm: Mapped[dict[str, Any]] = jdict()  # model, prompt version, price
    expires_at: Mapped[datetime | None]
    status: Mapped[str] = status("ideas", "draft")
    created_at: Mapped[datetime] = created()


class PlanSlot(Base):
    """A plan slot: account × date × number. Whether it was posted — from the publication."""

    __tablename__ = "plan_slots"
    __table_args__ = (
        status_check("plan_slots"),
        choice("format", "video", "photo", "carousel", "text"),
        choice("tier", "free", "paid"),
        choice("fill", "new", "reuse"),
        UniqueConstraint("account_id", "date", "index"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    date: Mapped[date]
    index: Mapped[int]
    window: Mapped[dict[str, Any]] = jdict()  # {start, end, timezone}
    target_at: Mapped[datetime]
    format: Mapped[str] = mapped_column(String(10), default="video")
    tier: Mapped[str] = mapped_column(String(10), default="free")
    fill: Mapped[str] = mapped_column(String(10), default="new")
    idea_id: Mapped[int | None] = mapped_column(ForeignKey("ideas.id"), index=True)
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", use_alter=True))
    texts: Mapped[dict[str, Any]] = jdict()
    deadline: Mapped[datetime]
    status: Mapped[str] = status("plan_slots", "open")
    created_at: Mapped[datetime] = created()
