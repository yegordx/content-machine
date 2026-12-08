"""Researcher collection and prefilter on a fake ScrapeCreators."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import count

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import costs, kv
from core.models import Account, Cost, Event, Exemplar, Snapshot, Source
from researcher import collect, prefilter
from researcher.sources import scrapecreators as sc
from tests.factories import character

NOW = datetime(2026, 11, 26, 14, 0, tzinfo=UTC)
ids = count(7_000_000_000_000_000_000)


def aweme(author="girl1", views=50_000, ms=12_000, desc="pov #liptrend", sound=None, **extra) -> dict:
    return {
        "aweme_id": str(next(ids)),
        "desc": desc,
        "create_time": int((NOW - timedelta(days=2)).timestamp()),
        "author": {"unique_id": author, "follower_count": 12_000, "signature": ""},
        "statistics": {"play_count": views, "digg_count": views // 10},
        "video": {"duration": ms, "width": 720, "height": 1280},
        "music": sound or {"id_str": "s1", "title": "song", "user_count": 500, "is_original_sound": False},
        **extra,
    }


def client(pages: dict[str, list[dict]], status: int = 200) -> sc.ScrapeCreators:
    def handler(req: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status, text="boom")
        items = pages.get(req.url.path, [])
        key = "search_item_list" if "keyword" in req.url.path else "aweme_list"
        body = {key: [{"aweme_info": i} for i in items] if key == "search_item_list" else items, "credits_charged": 1}
        return httpx.Response(200, content=json.dumps(body))

    return sc.ScrapeCreators(key="test", transport=httpx.MockTransport(handler))


def cand(**kw) -> sc.Candidate:
    return sc.tiktok(aweme(**kw))


# ── Prefilter ────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kw", "status", "reason"),
    [
        ({}, "queued", None),
        ({"aigc_info": {"aigc_label_type": 1}}, "signal", "ai_content"),
        ({"desc": "new look #aigirl"}, "signal", "ai_content"),
        ({"views": 2_500_000}, "signal", "million_views"),
        ({"ms": 75_000}, "queued", None),  # a vlog up to 3 min is a shot donor
        ({"ms": 200_000}, "signal", "too_long"),
        ({"desc": "first day #highschool"}, "rejected", "school"),
        ({"author": "teen.dance"}, "rejected", "minor"),
        (
            {"sound": {"id_str": "x", "is_original_sound": True, "has_human_voice": True, "language": "spanish"}},
            "rejected",
            "language",
        ),
        (
            {"sound": {"id_str": "y", "is_original_sound": False, "has_human_voice": True, "language": "spanish"}},
            "queued",
            None,
        ),
    ],
)
def test_prefilter_outcomes(kw: dict, status: str, reason: str | None) -> None:
    v = prefilter.check(cand(**kw), prefilter.Context())
    assert (v.status, v.reason) == (status, reason)


def test_blacklist_and_ai_competitor() -> None:
    ctx = prefilter.Context(blacklist={"bad"}, ai_authors={"aibot"})
    assert prefilter.check(cand(author="bad"), ctx).reason == "blacklist"
    assert (
        prefilter.check(cand(author="aibot", desc="#highschool"), ctx).reason == "ai_content"
    )  # AI — a signal before a rejection


def test_ai_competitor_wins_over_other_language() -> None:
    sound = {"id_str": "z", "is_original_sound": True, "has_human_voice": True, "language": "korean"}
    v = prefilter.check(cand(sound=sound, aigc_info={"created_by_ai": True}), prefilter.Context())
    assert v.status == "signal"


# ── Collection ───────────────────────────────────────────────────────────────────────────────────────────────


def radar(s: Session, phrase: str = "lip sync") -> Source:
    src = Source(platform="tiktok", kind="keyword", value=phrase, group="radar", origin="seed")
    s.add(src)
    s.flush()
    return src


def test_keyword_source_two_windows_statuses_and_costs(s: Session) -> None:
    ch = character(s)
    s.add(
        Account(
            character_id=ch.id,
            channel="tiktok",
            platform="tiktok",
            handle="our_mila",
            timezone="UTC",
            status="active",
        )
    )
    src = radar(s)
    page = [aweme(), aweme(views=3_000_000), aweme(desc="#schoolgirl"), aweme(author="our_mila")]
    res = collect.run_source(s, client({"/v1/tiktok/search/keyword": page}), src, NOW)
    # two pages (week and month) with the same results: the second gives duplicates
    assert res["new"] == 3 and res["duplicate"] == 3 and res["own"] == 2
    statuses = sorted(s.scalars(select(Exemplar.status).where(Exemplar.source_id == src.id)))
    assert statuses == ["queued", "rejected", "signal"]
    rows = s.scalars(select(Cost).where(Cost.module == "researcher")).all()
    assert len(rows) == 2 and {r.meta["group"] for r in rows} == {"radar"}
    assert {r.meta["params"]["date_posted"] for r in rows} == {"this-week", "this-month"}
    assert src.next_check_at == NOW + timedelta(hours=20) and src.stats["runs"] == 1


def test_sound_snapshot_once_and_hot_sound_becomes_source(s: Session) -> None:
    hot = {
        "id_str": "hot1",
        "title": "hit",
        "user_count": 60_000,
        "create_time": int((NOW - timedelta(days=10)).timestamp()),
    }
    cold = {"id_str": "cold1", "title": "quiet", "user_count": 400}
    page = [aweme(sound=hot), aweme(sound=hot), aweme(sound=cold)]
    collect.run_source(s, client({"/v1/tiktok/search/keyword": page}), radar(s), NOW)
    snaps = s.scalars(select(Snapshot).where(Snapshot.subject_type == "sound")).all()
    assert sorted(x.key for x in snaps) == ["tiktok:cold1", "tiktok:hot1"]
    sound_src = s.scalars(select(Source).where(Source.kind == "sound")).all()
    assert [x.value for x in sound_src] == ["hot1"] and sound_src[0].group == "sounds"


def test_sound_source_pages_its_videos(s: Session) -> None:
    src = Source(platform="tiktok", kind="sound", value="hot1", group="sounds", origin="discovered")
    s.add(src)
    s.flush()
    res = collect.run_source(s, client({"/v1/tiktok/song/videos": [aweme(), aweme()]}), src, NOW)
    assert res["new"] == 2 and src.next_check_at == NOW + timedelta(hours=24)


def test_provider_errors_switch_source_off(s: Session) -> None:
    src = radar(s)
    for _ in range(5):
        collect.run_source(s, client({}, status=500), src, NOW)
    assert src.enabled is False and src.failures == 5
    assert s.scalars(select(Event).where(Event.kind == "source_off")).one()


def test_budget_by_groups_and_daily_limit(s: Session) -> None:
    radar(s, "a")
    s.add(Source(platform="tiktok", kind="sound", value="s", group="sounds", origin="discovered"))
    s.flush()
    plan = collect.budgets(s)
    # no niche authors and requests — their share flows to radar and sounds; fixed shares are not touched
    assert plan["ai_competitors"] == pytest.approx(0.10) and plan["exploration"] == pytest.approx(0.10)
    assert plan["radar"] + plan["sounds"] == pytest.approx(0.80)
    assert plan["radar"] / plan["sounds"] == pytest.approx(22 / 28)

    assert collect.next_source(s, NOW).group in {"radar", "sounds"}
    c = costs.record(s, "researcher", "scrapecreators", Decimal("1.00"), 500, "credits", meta={"group": "radar"})
    c.created_at = NOW - timedelta(minutes=5)
    s.flush()
    assert collect.next_source(s, NOW) is None  # the $1 daily limit is used up


def test_minimal_collection_keeps_owner_and_competitors_only(s: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Minimal collection mode: owner sources, competitor feeds (AI and niche authors registered as competitors)
    and brain requests are collected; radar, sounds, scouting and niche authors from the library are not; no new
    sound and hashtag sources are started; only their examples are downloaded."""
    from core.knowledge import knowledge
    from core.models import Competitor
    from researcher import queue

    monkeypatch.setitem(knowledge().settings.researcher.model_extra, "minimal", True)
    off = [
        radar(s, "lip sync"),
        Source(platform="tiktok", kind="sound", value="s1", group="sounds", origin="discovered"),
        Source(platform="tiktok", kind="hashtag", value="grwm", group="exploration", origin="discovered"),
        Source(platform="tiktok", kind="account", value="LibraryGirl", group="niche_authors", origin="discovered"),
    ]
    on = [
        Source(platform="tiktok", kind="account", value="RivalGirl", group="niche_authors", origin="discovered"),
        Source(platform="tiktok", kind="account", value="ai_rival", group="ai_competitors", origin="discovered"),
        Source(platform="tiktok", kind="account", value="mine", group="niche_authors", origin="owner"),
    ]
    s.add_all([*off, *on, Competitor(name="rivalgirl", kind="niche_author", links=[])])
    s.flush()
    assert collect.budgets(s) == {"ai_competitors": 1.0, "niche_authors": 1.0}  # no shares: a total $1 a day
    seen = set()
    for _ in range(len(on) + 2):
        src = collect.next_source(s, NOW)
        if src is None:
            break
        seen.add(src.value)
        src.next_check_at = NOW + timedelta(hours=1)
        s.flush()
    assert seen == {"RivalGirl", "ai_rival", "mine"}
    hot = {"id_str": "hot9", "title": "hit", "user_count": 60_000,
           "create_time": int((NOW - timedelta(days=10)).timestamp())}  # fmt: skip
    page = [aweme(sound=hot, desc="#newtag #newtag2"), aweme(sound=hot, desc="#newtag"), aweme(desc="#newtag")]
    collect.run_source(s, client({"/v3/tiktok/profile/videos": page}), on[0], NOW)
    assert not s.scalar(select(Source).where(Source.value.in_(["hot9", "newtag"])))  # neither sounds nor scouting
    collect.run_source(s, client({"/v1/tiktok/search/keyword": [aweme()]}), off[0], NOW)  # an old radar source
    for ex in s.scalars(select(Exemplar).where(Exemplar.status == "queued")):
        ex.tech = {**(ex.tech or {}), "queue": {"value": 1.0, "value_no_demand": 1.0}}
    s.flush()
    assert {e.source_id for e in queue.pick(s, 10)} == {on[0].id}


def test_blacklist_from_kv(s: Session) -> None:
    kv.put(s, "blacklist:authors", {"tiktok": ["spammer"]})
    collect.run_source(s, client({"/v1/tiktok/search/keyword": [aweme(author="spammer")]}), radar(s), NOW)
    ex = s.scalars(select(Exemplar).where(Exemplar.author == "spammer")).one()
    assert (ex.status, ex.reject_stage, ex.reject_reason) == ("rejected", "meta", "blacklist")
    assert s.scalar(select(func.count()).select_from(Exemplar)) == 1


def test_funnel_report_counts_today(s: Session) -> None:
    from core.report import daily
    from researcher.report import funnel, funnel_text

    collect.run_source(s, client({"/v1/tiktok/search/keyword": [aweme(), aweme(desc="#highschool")]}), radar(s), NOW)
    f = funnel(s)
    assert f["status"] == {"queued": 1, "rejected": 1} and f["groups"]["radar"]["requests"] == 2
    text = funnel_text(s)
    assert "queued 1" in text and "School 1" in text and "radar 2 req." in text
    assert "Researcher: new 2" in daily(s)
