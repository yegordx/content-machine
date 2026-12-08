"""Competitors and creative breakdown: a list without cards, the author median and spikes, fresh numbers when a post
is seen again, the owner links file, a breakdown with a format and evidence,
/drop."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import kv, status, vectors
from core.knowledge import load, sync_formats
from core.models import Competitor, Cost, EmbText, Exemplar, Format, Source, TelegramInbox, TelegramOutbox
from researcher import collect, competitors, creative
from researcher.sources.base import Candidate

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def post(s: Session, pid: str, author: str, views: int, age_days: float, **extra: Any) -> Exemplar:
    """A post of an author whose views are measured now (NOW): the measurement age equals the post age."""
    ex = Exemplar(
        platform="tiktok",
        post_id=pid,
        url=f"https://www.tiktok.com/@{author}/video/{pid}",
        author=author,
        posted_at=NOW - timedelta(days=age_days),
        metrics={"views": views},
        tech={"metrics_at": NOW.isoformat(), **extra.pop("tech", {})},
        status=extra.pop("status", "signal"),
        **extra,
    )
    s.add(ex)
    s.flush()
    return ex


def candidate(pid: str, author: str, views: int) -> Candidate:
    return Candidate(platform="tiktok", post_id=pid, url=f"https://x/{pid}", author=author, metrics={"views": views})


# ── The list ────────────────────────────────────────────────────────────────────────────────────────────────────


def test_register_is_idempotent_and_ai_wins(s: Session) -> None:
    c = competitors.register(s, "tiktok", "@Nice.Girl", "niche_author", "test", NOW)
    assert c.status == "confirmed" and c.kind == "niche_author" and c.name == "nice.girl"
    src = s.scalar(select(Source).where(Source.value == "nice.girl", Source.kind == "account"))
    assert src.group == "niche_authors" and src.competitor_id == c.id
    again = competitors.register(s, "tiktok", "nice.girl", "ai", "AI posts", NOW)
    assert again.id == c.id and again.kind == "ai" and src.group == "ai_competitors"
    assert len(s.scalars(select(Competitor).where(Competitor.name == "nice.girl")).all()) == 1


def test_discover_ai_authors_and_tracked_niche_authors(s: Session) -> None:
    for i in range(2):
        post(
            s,
            f"ai{i}",
            "lily.ai",
            1000,
            5,
            reject_reason="ai_content",
            author_followers=50_000,
            caption="#aiinfluencer",
        )
    for i in range(3):  # only the platform "AI-generated" label (an effect, a template) — not a character
        post(s, f"fx{i}", "capcut.fx", 1000, 5, reject_reason="ai_content", author_followers=50_000)
    post(s, "ai9", "tiny.ai", 1000, 5, reject_reason="ai_content", author_followers=50_000)  # one post is too few
    post(s, "ai8", "small.ai", 1000, 5, reject_reason="ai_content", author_followers=100)
    post(s, "ai7", "small.ai", 1000, 5, reject_reason="ai_content", author_followers=100)  # too few followers
    s.add(Source(platform="tiktok", kind="account", value="barista.jo", group="niche_authors"))
    s.flush()
    assert competitors.discover(s, NOW) == 2
    kinds = {c.name: c.kind for c in s.scalars(select(Competitor))}
    assert kinds == {"lily.ai": "ai", "barista.jo": "niche_author"}


def test_drop_disables_feed_and_blocks_return(s: Session) -> None:
    competitors.register(s, "tiktok", "lily.ai", "ai", "test", NOW)
    assert "removed" in competitors.drop(s, "@lily.ai")
    assert not s.scalar(select(Source).where(Source.value == "lily.ai")).enabled
    assert competitors.register(s, "tiktok", "lily.ai", "ai", "again", NOW) is None
    s.add(TelegramInbox(update_id=91_001, kind="message", module="researcher", action="drop", payload="nobody"))
    s.flush()
    assert competitors.inbox(s) == 1
    assert "is not in the list" in s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id.desc())).first().text


# ── Median and spikes ───────────────────────────────────────────────────────────────────────────────────────────


def test_spikes_use_settled_posts_only(s: Session) -> None:
    competitors.register(s, "tiktok", "lily.ai", "ai", "test", NOW)
    for i in range(9):
        post(s, f"p{i}", "lily.ai", 20_000 + i * 1000, 5 + i)  # median 24 000
    big = post(s, "big", "lily.ai", 150_000, 4)  # 6.25 medians
    young = post(s, "young", "lily.ai", 900_000, 1)  # views are still growing — not counted
    small = post(s, "small", "lily.ai", 80_000, 20)  # 3.2 medians — a spike
    assert competitors.spikes(s, NOW) == 2
    assert big.tech["spike"]["x"] == pytest.approx(150_000 / 25_000, rel=0.01)
    assert "spike" in small.tech and "spike" not in young.tech
    stats = s.scalar(select(Competitor).where(Competitor.name == "lily.ai")).stats["tiktok"]
    assert stats["settled"] == 11 and stats["spikes"] == 2 and stats["posts"] == 12
    assert competitors.spikes(s, NOW) == 0  # does not mark a second time


def test_no_spikes_without_enough_settled_posts(s: Session) -> None:
    competitors.register(s, "tiktok", "new.ai", "ai", "test", NOW)
    for i in range(5):
        post(s, f"n{i}", "new.ai", 10_000, 5)
    post(s, "n9", "new.ai", 500_000, 5)
    assert competitors.spikes(s, NOW) == 0


def test_seen_again_post_gets_fresh_metrics(s: Session) -> None:
    collect.store(s, [candidate("777", "lily.ai", 1_000)], None, NOW - timedelta(days=3))
    collect.store(s, [candidate("777", "lily.ai", 90_000)], None, NOW)
    ex = s.scalar(select(Exemplar).where(Exemplar.post_id == "777"))
    assert ex.metrics["views"] == 90_000 and ex.tech["metrics_at"] == NOW.isoformat()


# ── Links file ──────────────────────────────────────────────────────────────────────────────────────────────────


def test_parse_refs_keeps_notes_and_skips_comments() -> None:
    text = "# header\n\nhttps://www.tiktok.com/@a/video/1 — hook pov\nlook https://www.tiktok.com/@b/video/2\n"
    assert competitors.parse_refs(text) == [
        ("https://www.tiktok.com/@a/video/1", "hook pov"),
        ("https://www.tiktok.com/@b/video/2", "look"),
    ]


class FakeSC:
    def __init__(self) -> None:
        self.calls = 0

    def video(self, url: str) -> dict[str, Any]:
        self.calls += 1
        pid = url.rsplit("/", 1)[-1]
        return {
            "credits_charged": 1,
            "aweme_detail": {
                "aweme_id": pid,
                "desc": "my morning #aiinfluencer" if pid == "2" else "day in my life",
                "create_time": 1795700000,
                "author": {"unique_id": f"author{pid}", "follower_count": 30000},
                "statistics": {"play_count": 400_000},
                "video": {"duration": 20000, "width": 1080, "height": 1920},
            },
        }

    def ig_post(self, url: str) -> dict[str, Any]:
        return {"credits_charged": 1, "data": {}}


def test_refs_file_taken_once_without_cards(s: Session, tmp_path: Path) -> None:
    f = tmp_path / "links.txt"
    f.write_text(  # Windows Notepad may save in cp1251 — the file is read in both encodings
        "https://www.tiktok.com/@a/video/1 «hook»\nhttps://www.tiktok.com/@b/video/2\nhttps://x.com/3\n",
        encoding="cp1251",
    )
    sc = FakeSC()
    out = competitors.read_refs(s, NOW, sc, f)
    assert out["taken"] == 2 and out["not_supported"] == 1 and out["left"] == 0
    ex = s.scalar(select(Exemplar).where(Exemplar.post_id == "1"))
    assert ex.tech["owner_ref"]["note"] == "«hook»"
    assert {c.name: c.kind for c in s.scalars(select(Competitor))} == {"author1": "niche_author", "author2": "ai"}
    assert not s.scalars(select(TelegramOutbox)).all()  # no cards
    assert competitors.read_refs(s, NOW, sc, f) == {} and sc.calls == 2  # every link once
    assert "https://x.com/3" in kv.get(s, competitors.REFS_KEY)["urls"]


# ── Creative breakdown ──────────────────────────────────────────────────────────────────────────────────────────

BREAKDOWN = {
    "format_hint": "day_in_life",
    "structure_summary": "6 shots; hook: day in my life text; progression: morning to night; payoff: loop; edit: cuts",
    "hook": {"seconds": 1.2, "visual": "window", "text": "day in my life", "mechanism": "aspirational"},
    "beats": ["hook", "moments", "payoff"],
    "shots": [
        {
            "t0": 0,
            "t1": 2,
            "what": "wakes up",
            "framing": "medium",
            "camera": "handheld",
            "place": "bedroom",
            "people": 1,
            "text": "7am",
        }
    ],
    "edit": {"cuts_per_10s": 3.5, "transitions": ["cut"], "text_style": "lowercase timestamps", "on_beat": True},
    "sound": {"kind": "trend_song", "mood": "chill"},
    "why_it_works": "aspirational routine with a fast rhythm",
    "production_guess": "photos_i2v",
    "safety": {"minor": False, "explicit": False},
}


def gemini_answer(payload: dict) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}],
                "usageMetadata": {"promptTokenCount": 9000, "candidatesTokenCount": 600},
            },
        )

    return httpx.MockTransport(handler)


@pytest.fixture
def video(tmp_path: Path) -> Path:
    p = tmp_path / "video.mp4"
    p.write_bytes(b"\x00" * 1024)
    return p


@pytest.fixture
def fake_vectors(monkeypatch: pytest.MonkeyPatch) -> None:
    def embed(texts: list[str], dev: str | None = None) -> list[list[float]]:
        return [[1.0, 0.0] if "day" in t.lower() or "moments" in t else [0.0, 1.0] for t in texts]

    monkeypatch.setattr(vectors, "embed_texts", embed)


def test_breakdown_records_format_evidence(s: Session, video: Path, fake_vectors: None) -> None:
    sync_formats(s, load())
    ex = post(s, "b1", "lily.ai", 150_000, 5, tech={"spike": {"x": 6.2}}, files={"video": str(video)})
    assert creative.breakdown_one(s, ex, gemini_answer(BREAKDOWN)) == "format:day_in_life"
    data = ex.semantics["creative"]
    assert data["match"]["format"] == "day_in_life" and data["match"]["evidence"] is True
    assert data["match"]["sims"]["day_in_life"] == 1.0
    evidence = s.get(Format, "day_in_life").evidence
    assert evidence == [{"exemplar_id": ex.id, "x": 6.2, "owner": False, "at": evidence[0]["at"]}]
    assert s.scalar(select(EmbText).where(EmbText.subject_id == str(ex.id), EmbText.kind == "structure"))
    assert s.scalar(select(Cost).where(Cost.exemplar_id == ex.id)).meta["stage"] == "creative"
    assert ex.status == "signal"  # the breakdown keeps the status: an AI video is knowledge, not a source


def test_unsafe_breakdown_is_not_evidence(s: Session, video: Path, fake_vectors: None) -> None:
    sync_formats(s, load())
    ex = post(s, "b2", "lily.ai", 150_000, 5, tech={"spike": {"x": 4.0}}, files={"video": str(video)})
    creative.breakdown_one(s, ex, gemini_answer({**BREAKDOWN, "safety": {"minor": True, "explicit": False}}))
    assert ex.semantics["creative"]["match"]["evidence"] is False
    assert s.get(Format, "day_in_life").evidence == []


def test_queue_owner_refs_first_then_spikes_by_weight(s: Session) -> None:
    old = post(s, "q1", "a", 10, 30, tech={"spike": {"x": 9.0}})  # big but old
    fresh = post(s, "q2", "a", 10, 1, tech={"spike": {"x": 4.0}})
    mine = post(s, "q3", "b", 10, 1, tech={"owner_ref": {"note": ""}})
    post(s, "q4", "a", 10, 1, tech={"spike": {"x": 5.0}}, status="rejected")  # rejected — not analyzed
    assert creative.queue(s, NOW, 3) == [mine.id, fresh.id, old.id]


def test_status_untouched_and_sources_disabled_after_drop(s: Session) -> None:
    c = competitors.register(s, "tiktok", "zed.ai", "ai", "test", NOW)
    status.move(s, c, "dismissed", "owner")
    assert competitors.find(s, "tiktok", "zed.ai").status == "dismissed"


def test_old_competitors_with_url_links_are_understood(s: Session) -> None:
    old = Competitor(name="creator8000", kind="niche_author", links=["https://www.tiktok.com/@creator8000"])
    status.created(s, old, "researcher")
    status.move(s, old, "confirmed", "owner")
    assert competitors.accounts(old) == [("tiktok", "creator8000")]
    assert competitors.find(s, "tiktok", "creator8000").id == old.id
    for i in range(8):
        post(s, f"o{i}", "creator8000", 10_000, 5)
    post(s, "o9", "creator8000", 90_000, 5)
    assert competitors.spikes(s, NOW) == 1


def test_small_author_lottery_is_not_a_spike(s: Session) -> None:
    competitors.register(s, "tiktok", "tiny.acc", "niche_author", "test", NOW)
    for i in range(9):
        post(s, f"t{i}", "tiny.acc", 300, 5)
    post(s, "viral", "tiny.acc", 100_000, 5)  # 333 medians, but the median 300 < 2000
    assert competitors.spikes(s, NOW) == 0
    assert s.scalar(select(Competitor).where(Competitor.name == "tiny.acc")).stats["tiktok"]["small"] is True


def test_old_rule_ai_without_persona_words_is_dismissed(s: Session) -> None:
    for i in range(2):
        post(s, f"c{i}", "capcut.fx", 1000, 5, reject_reason="ai_content")
    c = competitors.register(s, "tiktok", "capcut.fx", "ai", "2 AI posts in collection", NOW)
    assert competitors.recheck_ai(s) == 1 and c.status == "dismissed"
    assert not s.scalar(select(Source).where(Source.value == "capcut.fx")).enabled


def test_queue_caps_x_and_skips_irrelevant(s: Session) -> None:
    huge = post(s, "h1", "a", 10, 1, tech={"spike": {"x": 300.0}})
    good = post(s, "h2", "a", 10, 0, tech={"spike": {"x": 25.0}})
    teen = {"lite": {"gender": "female", "age_group": "teen"}}
    kid = post(s, "h3", "a", 10, 0, tech={"spike": {"x": 9.0}}, semantics=teen)
    assert creative.queue(s, NOW, 5) == [good.id, huge.id]
    assert kid.id not in creative.queue(s, NOW, 5)


def test_seed_ai_competitors_added_once(s: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "researcher").mkdir()
    (tmp_path / "researcher" / "seed.yaml").write_text("ai_competitors:\n  instagram: [demo.virtual]\n")
    monkeypatch.setattr(competitors, "ROOT", tmp_path)
    assert competitors.ensure_seed(s, NOW) == 1
    c = competitors.find(s, "instagram", "demo.virtual")
    assert c.kind == "ai" and s.scalar(select(Source).where(Source.value == "demo.virtual")).group == "ai_competitors"
    assert competitors.ensure_seed(s, NOW) == 0


# ── /ref: profiles and videos from the owner ───────────────────────────────────────────────────────────────────


def test_profile_or_post_link() -> None:
    assert competitors.profile_of("https://www.tiktok.com/@Nice.Girl?lang=en") == ("tiktok", "nice.girl")
    assert competitors.profile_of("https://www.instagram.com/some.virtual/") == ("instagram", "some.virtual")
    assert competitors.profile_of("https://www.tiktok.com/@nice/video/123") is None
    assert competitors.profile_of("https://vt.tiktok.com/ZSdemo002/") is None
    assert competitors.profile_of("https://www.instagram.com/reel/abc/") is None


class FeedClient:
    """An author feed: recent and popular are the same 6 videos; video v5 has ×4 the median views."""

    def page(self, platform: str, kind: str, value: str, cursor: Any = None, params: Any = None) -> Any:
        from researcher.sources.base import Page

        cands = []
        for i, (views, age) in enumerate(
            [(10_000, 3), (12_000, 5), (9_000, 8), (11_000, 12), (45_000, 4), (200_000, 200)]
        ):
            c = candidate(f"v{i}", value, views)
            c.posted_at, c.caption, c.author_bio = NOW - timedelta(days=age), "new look", "AI influencer, virtual girl"
            cands.append(c)
        return Page(candidates=cands, credits=1, raw_count=len(cands), params=params or {})


def test_ref_profile_takes_best_recent_and_marks_ai(s: Session) -> None:
    s.add(TelegramInbox(update_id=91_001, kind="message", module="researcher", action="ref",
                        payload="https://www.tiktok.com/@virt.girl great transitions"))  # fmt: skip
    s.flush()
    assert competitors.inbox(s, NOW, FeedClient()) == 1
    c = competitors.find(s, "tiktok", "virt.girl")
    assert c.kind == "ai"  # "AI influencer" in the profile
    marked = [ex for ex in s.scalars(select(Exemplar).where(Exemplar.author == "virt.girl")) if "owner_ref" in ex.tech]
    assert [ex.post_id for ex in marked][:1] == ["v4"] and marked[0].tech["owner_ref"]["note"] == "great transitions"
    assert all(ex.post_id != "v5" for ex in marked)  # an old viral (200 days) — not a fresh practice
    assert creative.queue(s, NOW, 3)[0] == marked[0].id  # owner links are analyzed first
    reply = s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id.desc())).first()
    assert "AI influencer" in reply.text and "×" in reply.text
