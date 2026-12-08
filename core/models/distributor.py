"""Distributor: publications."""

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from core.models.base import Base, choice, created, jdict, jlist, status, status_check


class Publication(Base):
    """A package ready to post and the posted post are one entity."""

    __tablename__ = "publications"
    __table_args__ = (
        status_check("publications"),
        choice("posted_by", "owner", "bot"),
        choice("detected_by", "feed", "owner_link"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    # empty for a post made outside the machine
    slot_id: Mapped[int | None] = mapped_column(ForeignKey("plan_slots.id"), unique=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    asset_ids: Mapped[list[Any]] = jlist()
    package_path: Mapped[str | None] = mapped_column(Text)
    texts: Mapped[dict[str, Any]] = jdict()
    notified_at: Mapped[datetime | None]
    reminded_at: Mapped[datetime | None]
    posted_at: Mapped[datetime | None]
    posted_late: Mapped[bool] = mapped_column(Boolean, default=False)
    post_url: Mapped[str | None] = mapped_column(Text)
    platform_post_id: Mapped[str | None] = mapped_column(String(100))
    detected_by: Mapped[str | None] = mapped_column(String(12))
    posted_by: Mapped[str] = mapped_column(String(10), default="owner")
    skip_reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = status("publications", "ready")
    created_at: Mapped[datetime] = created()
