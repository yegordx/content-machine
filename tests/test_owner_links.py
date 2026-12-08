"""Owner links and replies: analysis out of turn, even for a viral video; a card "fit / not fit and why"; the author
and the sound are learned; "Actually fit" overrides the filter; sources full of teens switch off by themselves; radar
phrases come from seed.yaml; a rotated video is recognized."""

from typing import Any

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.models import (
    Decision,
    Exemplar,
    Source,
    TelegramInbox,
    TelegramOutbox,
)
from researcher import analyze, collect, download, owner, queue
from tests.factories import character

updates = iter(range(70_000, 80_000))


def aweme(pid: str, views: int = 50_000, author: str = "nice.girl") -> dict[str, Any]:
    return {
        "aweme_id": pid,
        "desc": "after work vibes #fyp",
        "create_time": 1795700000,
        "author": {"unique_id": author, "follower_count": 12000},
        "statistics": {"play_count": views, "digg_count": 5000},
        "video": {"duration": 14000, "width": 1080, "height": 1920},
        "music": {"id_str": "7700000000000000001", "title": "original sound", "user_count": 900},
    }


class FakeSC:
    def __init__(self, items: dict[str, dict[str, Any]]) -> None:
        self.items = items

    def video(self, url: str) -> dict[str, Any]:
        pid = url.rstrip("/").rsplit("/", 1)[-1]
        return {"credits_charged": 1, "aweme_detail": self.items.get(pid, {})}

    def ig_post(self, url: str) -> dict[str, Any]:
        return {"credits_charged": 1, "data": {}}


def link(s: Session, text: str) -> None:
    s.add(TelegramInbox(update_id=next(updates), kind="message", module="researcher", action="link", payload=text))
    s.flush()


def texts(s: Session) -> list[str]:
    return [o.text for o in s.scalars(select(TelegramOutbox).where(TelegramOutbox.module == "researcher"))]


@pytest.fixture(autouse=True)
def no_cover(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(download, "cover", lambda *a, **k: None)


def test_link_of_million_clip_goes_first_and_reports(s: Session) -> None:
    from datetime import UTC, datetime

    at = datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
    sc = FakeSC({"777": aweme("777", views=3_000_000)})
    link(s, "look https://www.tiktok.com/@nice.girl/video/777 and this one https://instagram.com/reel/x")
    out = owner.tick(s, at, sc)
    assert out["owner:inbox"] == 1
    ex = s.scalar(select(Exemplar).where(Exemplar.post_id == "777"))
    assert ex.status == "queued" and ex.tech["owner_link"]["url"].endswith("/777")  # viral, but queued
    reply = texts(s)[-1]
    assert "out of turn" in reply and "video not found" in reply  # an Instagram link is analyzed too
    queue.score_new(s, limit=10, at=at)
    assert ex.tech["queue"]["value"] == queue.OWNER_VALUE
    assert queue.pick(s, 1)[0].id == ex.id
    # the analysis passed: in the library, fit
    ex.status = "in_library"
    ex.semantics = {"lite": {"age_group": "young_adult", "outfit_level": "regular", "summary": "she lip-syncs"}}
    ex.producibility = {"video_by_example": {"ok": True, "why": [], "pending": []}}
    s.flush()
    assert owner.report_done(s, at) == 1 and owner.report_done(s, at) == 0  # the card goes once
    card = s.scalar(select(TelegramOutbox).where(TelegramOutbox.subject_id == str(ex.id)))
    assert "🔗 Your link" in card.text and "✅ fit" in card.text and card.not_before is None
    srcs = {(x.kind, x.value, x.origin) for x in s.scalars(select(Source))}
    assert ("account", "nice.girl", "owner") in srcs and ("sound", "7700000000000000001", "owner") in srcs


def test_link_not_fit_explained_and_owner_override(s: Session) -> None:
    from datetime import UTC, datetime

    at = datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
    link(s, "https://www.tiktok.com/@nice.girl/video/888")
    owner.tick(s, at, FakeSC({"888": aweme("888")}))
    ex = s.scalar(select(Exemplar).where(Exemplar.post_id == "888"))
    ex.status = "in_library"
    ex.tech = {**ex.tech, "camera_static": False, "camera_shift": 0.28}
    ex.producibility = {"video_by_example": {"ok": False, "why": ["camera", "beauty_filter"], "pending": []}}
    s.flush()
    owner.report_done(s, at)
    card = s.scalar(select(TelegramOutbox).where(TelegramOutbox.subject_id == str(ex.id)))
    assert "the camera moves" in card.text and "beauty filter" in card.text
    d = Decision(
        subject_type="exemplar", subject_id=str(ex.id), gate="library", verdict="reject", reasons=["fit_actually"]
    )
    s.add(d)
    s.flush()
    s.add(
        TelegramInbox(
            update_id=next(updates), kind="callback", module="researcher", action="decision", payload=str(d.id)
        )
    )
    s.add(TelegramInbox(update_id=next(updates), kind="message", module="researcher", action="find", payload="x"))
    s.flush()
    owner.tick(s, at)
    assert ex.producibility["video_by_example"]["ok"] is True and ex.producibility["video_by_example"]["owner"]
    find = s.scalar(select(TelegramInbox).where(TelegramInbox.action == "find"))
    assert find.handled is False  # other modules' commands are not touched


def test_teen_heavy_source_turns_off(s: Session) -> None:
    teen = Source(platform="tiktok", kind="keyword", value="lip sync x", group="radar", origin="seed")
    ok = Source(platform="tiktok", kind="keyword", value="gym girl x", group="radar", origin="seed")
    mine = Source(platform="tiktok", kind="account", value="auth", group="niche_authors", origin="owner")
    s.add_all([teen, ok, mine])
    s.flush()
    for i, (src, minor) in enumerate([(teen, 1)] * 4 + [(teen, 0)] + [(ok, 1)] * 2 + [(ok, 0)] * 3):
        s.add(
            Exemplar(
                platform="tiktok",
                post_id=f"t{i}",
                url="u",
                source_id=src.id,
                status="rejected" if minor else "in_library",
                reject_stage="semantic" if minor else None,
                reject_reason="minor" if minor else None,
            )
        )
    s.flush()
    assert collect.teen_check(s) == 1
    assert not teen.enabled and teen.stats["teens"] == "4/5" and ok.enabled and mine.enabled


def test_seed_file_is_the_radar(s: Session) -> None:
    old = Source(platform="tiktok", kind="keyword", value="dance trend x", group="radar", origin="seed")
    s.add(old)
    s.flush()
    assert collect.seed(s, ["girlfriend pov x"]) == 1
    assert not old.enabled and old.stats["off"] == "seed"
    collect.seed(s, ["girlfriend pov x", "dance trend x"])
    assert old.enabled  # back in the file — enabled again


def test_rotation_found_by_faces(monkeypatch: pytest.MonkeyPatch) -> None:
    # a "face" is found only in the lying frame (wider than tall) — the video was shot sideways
    monkeypatch.setattr(analyze, "_faces_in", lambda frames: sum(f.shape[1] > f.shape[0] for f in frames))
    frames = [np.zeros((8, 4, 3), dtype=np.uint8) for _ in range(6)]
    assert analyze.rotation(frames) == 90
    monkeypatch.setattr(analyze, "_faces_in", lambda frames: len(frames))
    assert analyze.rotation(frames) == 0  # upright


def test_search_learns_from_good_lookalike_clips(s: Session) -> None:
    ch = character(s)
    ch.card = {
        "look": {
            "gender": "female",
            "build": "slim",
            "skin_monk": 3,
            "hair": {"length": "long", "worn": "down", "tone": "black"},
        }
    }
    s.flush()
    good = Exemplar(
        platform="tiktok",
        post_id="lk1",
        url="u",
        author="brunette.anna",
        status="in_library",
        sound={"id": "7700000000000000555"},
        semantics={"lite": {"gender": "female", "hair_length": "long", "build": "slim", "skin_tone": "light"}},
        producibility={"video_by_example": {"ok": True}},
    )
    far = Exemplar(
        platform="tiktok",
        post_id="lk2",
        url="u",
        author="other.girl",
        status="in_library",
        semantics={"lite": {"gender": "female", "hair_length": "long", "build": "slim", "skin_tone": "dark"}},
        producibility={"video_by_example": {"ok": True}},
    )
    s.add_all([good, far])
    s.flush()
    assert collect.learn_from_library(s) == 1
    srcs = {(x.kind, x.value) for x in s.scalars(select(Source).where(Source.origin == "discovered"))}
    assert ("account", "brunette.anna") in srcs and ("sound", "7700000000000000555") in srcs
    assert ("account", "other.girl") not in srcs
    assert collect.learn_from_library(s) == 0  # does not add twice


def test_instagram_parser_three_shapes_and_link(s: Session) -> None:
    from researcher.sources import scrapecreators as sc_mod

    search = {
        "shortcode": "DgA1",
        "url": "https://www.instagram.com/reel/DgA1/",
        "caption": "pilates morning #pilates",
        "taken_at": "2026-11-24T18:26:21.000Z",
        "video_view_count": 2441,
        "like_count": 94,
        "video_duration": 11,
        "video_url": "https://cdn/v.mp4",
        "thumbnail_src": "https://cdn/c.jpg",
        "owner": {"username": "Anna.Pilates"},
        "clips_music_attribution_info": {
            "audio_id": "204",
            "song_name": "Ethereal",
            "artist_name": "Rosa",
            "uses_original_audio": False,
        },
    }
    c = sc_mod.instagram(search)
    assert c.author == "anna.pilates" and c.metrics["views"] == 2441 and c.cover_url == "https://cdn/c.jpg"
    assert c.sound["id"] == "204" and c.sound["track"] == "Ethereal" and c.posted_at.year == 2026
    reel = {
        "code": "DgB2",
        "taken_at": 1795718602,
        "play_count": 851,
        "video_duration": 9.1,
        "video_versions": [{"url": "https://cdn/r.mp4"}],
        "image_versions2": {"candidates": [{"url": "https://cdn/r.jpg"}]},
        "user": {"username": "anna.pilates"},
        "caption": {"text": "hi"},
    }
    c2 = sc_mod.instagram({"media": reel})
    assert c2.metrics["views"] == 851 and c2.media_url == "https://cdn/r.mp4" and c2.cover_url == "https://cdn/r.jpg"
    post = {
        "shortcode": "DgC3",
        "taken_at_timestamp": 1795718602,
        "video_play_count": 5537,
        "video_url": "https://cdn/p.mp4",
        "edge_media_to_caption": {"edges": [{"node": {"text": "hello #fyp"}}]},
        "owner": {"username": "anna.pilates"},
        "ai_label_info": [{"label": "AI info"}],
    }
    c3 = sc_mod.instagram({"xdt_shortcode_media": post})
    assert c3.caption == "hello #fyp" and c3.metrics["views"] == 5537 and c3.ai_label

    class FakeIG:
        def ig_post(self, url: str) -> dict:
            return {"credits_charged": 1, "data": {"xdt_shortcode_media": {**post, "ai_label_info": None}}}

    from datetime import UTC, datetime

    reply = owner.add_link(
        s, "https://www.instagram.com/reel/DgC3/", datetime(2026, 11, 27, 18, 0, tzinfo=UTC), FakeIG()
    )
    ex = s.scalar(select(Exemplar).where(Exemplar.platform == "instagram", Exemplar.post_id == "DgC3"))
    assert ex is not None and ex.tech["owner_link"] and "out of turn" in reply


def test_instagram_radar_requests_and_seed(s: Session) -> None:
    src = Source(platform="instagram", kind="keyword", value="pilates girl", group="radar", origin="seed")
    assert collect._requests(src) == [{"params": {"date_posted": "last-month"}}]
    assert collect.seed(s, ["pilates girl x"], "instagram") == 1
    tt = Source(platform="tiktok", kind="keyword", value="tt phrase", group="radar", origin="seed")
    s.add(tt)
    s.flush()
    collect.seed(s, ["pilates girl x"], "instagram")
    assert tt.enabled  # TikTok phrases are not touched


def test_find_and_source_commands_and_request_lifecycle(s: Session) -> None:
    from datetime import UTC, datetime, timedelta

    from core.models import ResearchRequest
    from researcher import requests

    at = datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
    for action, payload in (
        ("find", "brunette pilates lip sync"),
        ("source", "https://www.instagram.com/anna.pilates/"),
    ):
        s.add(
            TelegramInbox(update_id=next(updates), kind="message", module="researcher", action=action, payload=payload)
        )
    s.flush()
    out = requests.tick(s, at)
    assert out["requests:owner"] == 2
    req = s.scalar(select(ResearchRequest).where(ResearchRequest.origin == "owner"))
    assert req.status == "active"
    srcs = {(x.platform, x.kind, x.value, x.group) for x in s.scalars(select(Source))}
    assert ("tiktok", "keyword", "brunette pilates lip sync", "requests") in srcs
    assert ("instagram", "keyword", "brunette pilates lip sync", "requests") in srcs
    assert ("instagram", "account", "anna.pilates", "niche_authors") in srcs
    req.created_at = at - timedelta(hours=49)  # expired — the request is closed, its sources are off
    s.flush()
    assert requests.tick(s, at)["requests:closed"] == 1 and req.status == "done"
    assert not any(x.enabled for x in s.scalars(select(Source).where(Source.group == "requests")))
