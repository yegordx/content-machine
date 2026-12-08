"""A uniform candidate and a results page. A new provider is a new adapter; the funnel does not change."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Candidate:
    platform: str
    post_id: str
    url: str
    kind: str = "video"  # video / photo / carousel
    author: str | None = None
    author_followers: int | None = None
    author_bio: str = ""
    caption: str = ""
    posted_at: datetime | None = None
    duration_s: float | None = None
    media_url: str | None = None  # direct file link, if the provider gave one
    cover_url: str | None = None
    hashtags: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)  # views, likes, comments, reposts, saves
    sound: dict[str, Any] = field(default_factory=dict)  # id, track, artist, original, voice, language, uses …
    ai_label: bool = False  # the platform's "AI-generated" label
    tech: dict[str, Any] = field(default_factory=dict)  # width, height


@dataclass
class Page:
    candidates: list[Candidate]
    credits: int
    raw_count: int
    next_cursor: Any = None
    params: dict[str, Any] = field(default_factory=dict)
