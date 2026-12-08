"""Metadata prefilter — step 2 of the funnel.

A signal first: an AI video or an AI competitor in any language, a viral video, longer than 60 s. Then a refusal: the
blacklist, unsafe words, an original sound with speech not in English. The rest goes to the download queue. Another
look or style is not cut off: it is a feature for matching, not a filter.
"""

import re
from dataclasses import dataclass, field

from core.knowledge import knowledge
from researcher.sources.base import Candidate


@dataclass
class Context:
    blacklist: set[str] = field(default_factory=set)  # author handles
    ai_authors: set[str] = field(default_factory=set)  # confirmed AI competitors


@dataclass
class Verdict:
    status: str  # queued, signal, rejected
    reason: str | None = None
    stage: str | None = None  # meta for a refusal


def _text(c: Candidate) -> str:
    return " ".join([c.caption, c.author or "", c.author_bio, " ".join(c.hashtags)]).lower()


def _has(words: list[str], text: str) -> bool:
    return any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", text) for w in words)


def check(c: Candidate, ctx: Context) -> Verdict:
    cfg = knowledge().settings.researcher
    words = cfg.prefilter_words
    signal = cfg.signal
    text = _text(c)
    if c.ai_label or (c.author or "") in ctx.ai_authors or _has(words["ai"], text):
        return Verdict("signal", "ai_content")
    if (c.metrics.get("views") or 0) > signal["million_views"]:
        return Verdict("signal", "million_views")
    if (c.duration_s or 0) > signal["max_duration_s"]:
        return Verdict("signal", "too_long")
    if (c.author or "") in ctx.blacklist:
        return Verdict("rejected", "blacklist", "meta")
    for reason in ("minor", "school", "explicit"):
        if _has(words[reason], text):
            return Verdict("rejected", reason, "meta")
    s = c.sound
    if s.get("original") and s.get("voice") and s.get("language") and s["language"] not in cfg.sounds["languages"]:
        return Verdict("rejected", "language", "meta")  # the author's speech is not English; songs in any language pass
    return Verdict("queued")
