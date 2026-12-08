"""Producer: jobs, job_steps, assets."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, Float, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from core.models.base import Base, choice, created, jdict, jlist, status, status_check, updated


class Job(Base):
    """Execution of an idea by a recipe. The brain creates it (queued), then the Producer moves the statuses. A shot job
    is a child of an assembly job: parent_id and child_key "shot:phase:attempt" — one shot is never created twice,
    even after a restart."""

    __tablename__ = "jobs"
    __table_args__ = (
        status_check("jobs"),
        choice("purpose", "production", "test"),
        UniqueConstraint("parent_id", "child_key"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    idea_id: Mapped[int | None] = mapped_column(ForeignKey("ideas.id"), index=True)  # empty for tests
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), index=True)
    child_key: Mapped[str | None] = mapped_column(String(40))
    recipe_id: Mapped[str] = mapped_column(String(40))
    recipe_version: Mapped[str] = mapped_column(String(20))
    purpose: Mapped[str] = mapped_column(String(12), default="production")
    params: Mapped[dict[str, Any]] = jdict()  # inputs, seed, card version, LoRA id — the job finishes on these
    current_step: Mapped[str | None] = mapped_column(String(40))
    attempts: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[Decimal] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)  # a request field set by the brain
    status: Mapped[str] = status("jobs", "queued")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()


class JobStep(Base):
    """A job step: a generator, a tool or a gate. external_task_id is written before waiting."""

    __tablename__ = "job_steps"
    __table_args__ = (
        status_check("job_steps"),
        choice("kind", "generator", "tool", "gate", "fanout", "join"),
        UniqueConstraint("job_id", "n"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    n: Mapped[int]  # attempt number of the step within the job
    step: Mapped[str] = mapped_column(String(40))  # recipe step id
    kind: Mapped[str] = mapped_column(String(10))
    tool: Mapped[str] = mapped_column(String(40))  # generator, tool or gate
    tool_version: Mapped[str] = mapped_column(String(20), default="")
    inputs: Mapped[dict[str, Any]] = jdict()
    outputs: Mapped[dict[str, Any]] = jdict()
    external_task_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    attempts: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[Decimal] = mapped_column(default=0)
    time_s: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = status("job_steps", "pending")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()


class Asset(Base):
    """Any produced file. Lineage — parents."""

    __tablename__ = "assets"
    __table_args__ = (status_check("assets"), choice("tier", "free", "paid"))
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # frame, video, photo, carousel, dataset_image …
    path: Mapped[str] = mapped_column(Text)
    parents: Mapped[list[Any]] = jlist()
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), index=True)
    step_id: Mapped[int | None] = mapped_column(ForeignKey("job_steps.id"))
    dataset_id: Mapped[int | None] = mapped_column(ForeignKey("datasets.id"), index=True)
    tech: Mapped[dict[str, Any]] = jdict()
    final: Mapped[bool] = mapped_column(Boolean, default=False)
    tier: Mapped[str] = mapped_column(String(10), default="free")
    status: Mapped[str] = status("assets", "new")
    created_at: Mapped[datetime] = created()
