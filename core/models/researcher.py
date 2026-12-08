"""Researcher — the shared library: sources, competitors, research_requests, exemplars, trends, formats, shots,
snapshots."""

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, Float, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from core.models.base import Base, choice, created, jdict, jlist, status, status_check, updated


class Competitor(Base):
    """An AI character or a live creator of the niche; their accounts on platforms are sources rows."""

    __tablename__ = "competitors"
    __table_args__ = (status_check("competitors"), choice("kind", "ai", "niche_author"))
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str | None] = mapped_column(String(20))  # the owner decides by a card
    evidence: Mapped[dict[str, Any]] = jdict()
    links: Mapped[list[Any]] = jlist()
    stats: Mapped[dict[str, Any]] = jdict()
    status: Mapped[str] = status("competitors", "proposed")
    created_at: Mapped[datetime] = created()


class Source(Base):
    """Where to search: keyword, hashtag, account, sound, feed."""

    __tablename__ = "sources"
    __table_args__ = (
        choice("origin", "seed", "discovered", "brain", "owner"),
        UniqueConstraint("platform", "kind", "value"),
        Index("ix_sources_due", "enabled", "next_check_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(20))
    value: Mapped[str] = mapped_column(Text)
    group: Mapped[str] = mapped_column(String(30))  # budget share: radar, sounds, niche_authors …
    competitor_id: Mapped[int | None] = mapped_column(ForeignKey("competitors.id"))
    origin: Mapped[str] = mapped_column(String(20), default="seed")
    provider: Mapped[str] = mapped_column(String(30), default="scrapecreators")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_check_at: Mapped[datetime | None]
    failures: Mapped[int] = mapped_column(default=0)
    stats: Mapped[dict[str, Any]] = jdict()
    created_at: Mapped[datetime] = created()


class ResearchRequest(Base):
    """A hint for the Researcher from the brain or the owner."""

    __tablename__ = "research_requests"
    __table_args__ = (status_check("research_requests"), choice("origin", "brain", "owner"))
    id: Mapped[int] = mapped_column(primary_key=True)
    origin: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)
    params: Mapped[dict[str, Any]] = jdict()
    found: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = created()
    closed_at: Mapped[datetime | None]
    status: Mapped[str] = status("research_requests", "new")


class Exemplar(Base):
    """A found post. Statuses are the Researcher funnel."""

    __tablename__ = "exemplars"
    __table_args__ = (
        status_check("exemplars"),
        choice("kind", "video", "photo", "carousel"),
        choice("reject_stage", "meta", "tech", "semantic"),
        UniqueConstraint("platform", "post_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(20))
    post_id: Mapped[str] = mapped_column(String(100))
    url: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(10), default="video")
    author: Mapped[str] = mapped_column(String(200), default="")
    author_followers: Mapped[int | None]
    posted_at: Mapped[datetime | None]
    caption: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[list[Any]] = jlist()
    metrics: Mapped[dict[str, Any]] = jdict()
    sound: Mapped[dict[str, Any]] = jdict()
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"), index=True)
    request_id: Mapped[int | None] = mapped_column(ForeignKey("research_requests.id"))
    claims: Mapped[list[Any]] = jlist()  # [{character_id, platform, until}] — reserved for 30 days
    files: Mapped[dict[str, Any]] = jdict()
    files_deleted_at: Mapped[datetime | None]
    tech: Mapped[dict[str, Any]] = jdict()
    semantics: Mapped[dict[str, Any]] = jdict()
    producibility: Mapped[dict[str, Any]] = jdict()  # recipe → {ok, why}
    analysis_versions: Mapped[dict[str, Any]] = jdict()
    reject_stage: Mapped[str | None] = mapped_column(String(10))
    reject_reason: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = status("exemplars", "found")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()

    def sem(self) -> dict[str, Any]:
        """The exemplar's meaning: the quick breakdown with the full one on top; an empty field of the full one does not
        overwrite the quick one."""
        lite = (self.semantics or {}).get("lite", {})
        full = {k: v for k, v in (self.semantics or {}).get("full", {}).items() if v is not None}
        return {**lite, **full}


class ExemplarHash(Base):
    """Perceptual frame hashes — finding one video on different platforms."""

    __tablename__ = "exemplar_hashes"
    exemplar_id: Mapped[int] = mapped_column(ForeignKey("exemplars.id", ondelete="CASCADE"), primary_key=True)
    hash: Mapped[int] = mapped_column(primary_key=True, index=True)


class Trend(Base):
    """What many repeat: a sound, a format, a meme, a challenge, a POV topic."""

    __tablename__ = "trends"
    __table_args__ = (status_check("trends"), choice("kind", "sound", "format"), UniqueConstraint("kind", "key"))
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    key: Mapped[str] = mapped_column(String(200))  # platform:sound id or cluster number
    platforms: Mapped[list[Any]] = jlist()
    title: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    categories: Mapped[list[Any]] = jlist()
    strength: Mapped[float] = mapped_column(Float, default=0.0)
    components: Mapped[dict[str, Any]] = jdict()
    state: Mapped[str] = status("trends", "emerging")
    first_seen_at: Mapped[datetime] = created()
    peak_at: Mapped[datetime | None]
    last_seen_at: Mapped[datetime | None]
    owner_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    pause_reason: Mapped[str | None] = mapped_column(Text)


class TrendMember(Base):
    """A trend–exemplar link: the exemplar's main or additional trend."""

    __tablename__ = "trend_members"
    __table_args__ = (choice("role", "main", "extra"),)
    trend_id: Mapped[int] = mapped_column(ForeignKey("trends.id", ondelete="CASCADE"), primary_key=True)
    exemplar_id: Mapped[int] = mapped_column(
        ForeignKey("exemplars.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(10), default="main")
    similarity: Mapped[float | None] = mapped_column(Float)


class Format(Base):
    """A format — how a video is built: story parts, shots, rhythm, text. Starting formats are defined in
    knowledge/formats/ (git), the ones found by the machine — here, with a version; the state lives here."""

    __tablename__ = "formats"
    __table_args__ = (
        status_check("formats"),
        choice("family", "single", "story"),
        choice("origin", "seed", "discovered"),
    )
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # slug: day_in_life
    title: Mapped[str] = mapped_column(String(200))
    family: Mapped[str] = mapped_column(String(10))
    origin: Mapped[str] = mapped_column(String(12), default="seed")
    definition: Mapped[dict[str, Any]] = jdict()
    version: Mapped[str] = mapped_column(String(20))  # definition hash
    evidence: Mapped[list[Any]] = jlist()  # spikes as evidence: [{exemplar_id, x, at}]
    stats: Mapped[dict[str, Any]] = jdict()  # results of the format's ideas: w, l
    status: Mapped[str] = status("formats", "candidate")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()


class Shot(Base):
    """A 1.5–6 s shot of one camera take: a motion donor from a library video or our own finished shot."""

    __tablename__ = "shots"
    __table_args__ = (
        status_check("shots"),
        choice("origin", "donor", "own"),
        CheckConstraint("(exemplar_id IS NOT NULL) <> (asset_id IS NOT NULL)", name="source"),
        CheckConstraint("t1 > t0", name="span"),
        UniqueConstraint("exemplar_id", "t0"),
        UniqueConstraint("asset_id", "t0"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    exemplar_id: Mapped[int | None] = mapped_column(ForeignKey("exemplars.id"), index=True)  # donor
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id"), index=True)  # our own shot
    origin: Mapped[str] = mapped_column(String(10), default="donor")
    t0: Mapped[float] = mapped_column(Float)  # start and end in the source video, s
    t1: Mapped[float] = mapped_column(Float)
    file: Mapped[str | None] = mapped_column(Text)  # the cut 720p shot in storage/shots/
    tech: Mapped[dict[str, Any]] = jdict()
    semantics: Mapped[dict[str, Any]] = jdict()
    producibility: Mapped[dict[str, Any]] = jdict()  # shot recipe → {ok, why}
    uses: Mapped[list[Any]] = jlist()  # [{character_id, platform, idea_id, at}] — novelty and reservation
    status: Mapped[str] = status("shots", "new")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()


class Snapshot(Base):
    """A time series of metrics — one for all. Append only."""

    __tablename__ = "snapshots"
    __table_args__ = (
        CheckConstraint("subject_id IS NOT NULL OR key IS NOT NULL", name="subject"),
        Index("ix_snapshots_subject", "subject_type", "subject_id", "taken_at"),
        Index("ix_snapshots_key", "subject_type", "key", "taken_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    subject_type: Mapped[str] = mapped_column(String(20))  # exemplar, sound, trend, publication, account, source
    subject_id: Mapped[int | None]
    key: Mapped[str | None] = mapped_column(String(200))
    taken_at: Mapped[datetime] = created()
    values: Mapped[dict[str, Any]] = jdict()
