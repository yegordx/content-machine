"""Distributor and Analytics: a package in a folder, notification and reminders, the post found in the feed or by
link, skip, back to stock; scheduled measurements, interpolation, report."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from analytics import feed
from analytics import report as areport
from analytics import worker as aworker
from brain import plan
from core import kv
from core.models import (
    Account,
    Asset,
    Decision,
    Event,
    Exemplar,
    Idea,
    Job,
    PlanSlot,
    Publication,
    Shot,
    Snapshot,
    TelegramInbox,
    TelegramOutbox,
)
from distributor import package
from distributor import worker as dw
from tests.factories import character

DAY = date(2026, 11, 28)
START = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)  # 07:00 ET = 13:00 owner time
END = START + timedelta(hours=2)
TARGET = START + timedelta(hours=1)  # 14:00 owner time
CAPTION = "after a 10h shift this is all i want 🤍"
updates = iter(range(50_000, 60_000))


class FakeSC:
    """A fake ScrapeCreators: a feed and one video."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.author = {"unique_id": "mila_t", "follower_count": 240, "total_favorited": 2000, "aweme_count": 22}
        self.videos: dict[str, dict[str, Any] | None] = {}
        self.calls: list[str] = []

    def add(self, pid: str, created: datetime, caption: str, dur_ms: int = 15000, views: int = 100) -> None:
        self.items.insert(
            0,
            {
                "aweme_id": pid,
                "create_time": int(created.timestamp()),
                "desc": caption,
                "video": {"duration": dur_ms},
                "statistics": {"play_count": views, "digg_count": 10, "comment_count": 1},
                "author": self.author,
                "status": {"is_delete": False},
            },
        )

    def feed(self, handle: str) -> dict[str, Any]:
        self.calls.append("feed")
        return {"credits_charged": 1, "aweme_list": list(self.items)}

    def video(self, url: str) -> dict[str, Any]:
        self.calls.append("video")
        pid = url.rstrip("/").rsplit("/", 1)[-1]
        found = self.videos.get(pid) or next((i for i in self.items if i["aweme_id"] == pid), None)
        return {"credits_charged": 1, "aweme_detail": found or {}}


@pytest.fixture
def world(s: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(package, "PACKAGES", tmp_path / "packages")
    monkeypatch.setattr(package, "duration", lambda p: 15.0)
    ch = character(s)
    acc = Account(
        character_id=ch.id,
        channel="tiktok",
        platform="tiktok",
        handle="mila_t",
        timezone="America/New_York",
        posting_windows=[{"start": "07:00", "end": "09:00"}],
        status="active",
    )
    s.add(acc)
    s.flush()
    video = tmp_path / "final_1080x1920.mp4"
    video.write_bytes(b"\x00" * 32)
    ex = Exemplar(
        platform="tiktok",
        post_id="src1",
        url="https://www.tiktok.com/@x/video/src1",
        author="x",
        kind="video",
        status="in_library",
        sound={"id": "7600000000000000001", "track": "original sound - demo", "song": None},
    )
    s.add(ex)
    s.flush()
    idea = Idea(
        character_id=ch.id,
        platform="tiktok",
        origin="trend",
        exemplar_id=ex.id,
        recipe_id="video_by_example",
        recipe_version="v",
        card_version=1,
        content={
            "caption": CAPTION,
            "hashtags": ["afterwork", "#fyp", "dance"],
            "text_on_screen": "me after work",
            "sound_note": "same sound",
        },
        score_snapshot={"value": 0.3},
        llm={},
        status="approved",
    )
    s.add(idea)
    s.flush()
    job = Job(
        character_id=ch.id, idea_id=idea.id, recipe_id="video_by_example", recipe_version="v", purpose="production"
    )
    s.add(job)
    s.flush()
    asset = Asset(character_id=ch.id, job_id=job.id, kind="video", path=str(video), final=True, status="approved")
    s.add(asset)
    s.flush()
    slot = PlanSlot(
        character_id=ch.id,
        account_id=acc.id,
        date=DAY,
        index=0,
        window={"start": "07:00", "end": "09:00", "timezone": "America/New_York"},
        target_at=TARGET,
        deadline=START - timedelta(hours=3),
        format="video",
        tier="free",
        status="assigned",
        idea_id=idea.id,
        asset_id=asset.id,
        texts=idea.content,
    )
    s.add(slot)
    s.flush()
    kv.put(s, f"distributor:watch_since:{acc.id}", {"at": (START - timedelta(days=1)).isoformat()})
    return {"acc": acc, "slot": slot, "asset": asset, "idea": idea, "ex": ex, "sc": FakeSC(), "tmp": tmp_path}


def pub_of(s: Session, slot: PlanSlot) -> Publication:
    return s.scalar(select(Publication).where(Publication.slot_id == slot.id))


def outbox(s: Session) -> list[str]:
    return [o.text for o in s.scalars(select(TelegramOutbox).where(TelegramOutbox.module == "distributor"))]


def test_package_folder_and_notification(s: Session, world: dict[str, Any]) -> None:
    at = START - timedelta(hours=20)  # 17:00 owner time the day before — inside the owner's hours
    out = dw.tick(s, at)
    assert out["packages"] == 1 and out["notified"] == 1
    pub = pub_of(s, world["slot"])
    folder = Path(pub.package_path)
    assert folder.name == f"14-00_video_by_example_{world['slot'].id}" and folder.parent.name == "2026-11-28"
    assert (folder / "01.mp4").exists() and (folder / "caption.txt").read_text(encoding="utf-8") == CAPTION
    assert (folder / "hashtags.txt").read_text(encoding="utf-8") == "#afterwork #fyp #dance"
    sound = (folder / "sound.txt").read_text(encoding="utf-8")
    assert "https://www.tiktok.com/music/original-sound-demo-7600000000000000001" in sound
    post = (folder / "post.txt").read_text(encoding="utf-8")
    assert "post at 14:00 your time (08:00 ET), window until 15:00" in post and "AI-generated" in post
    assert "waiting to be posted" in (folder.parent / "plan.txt").read_text(encoding="utf-8")
    assert pub.status == "notified" and pub.texts["duration_s"] == 15.0
    card = s.scalar(select(TelegramOutbox).where(TelegramOutbox.subject_id == str(pub.id)))
    assert "📦 New post" in card.text and card.buttons[0][0]["data"] == "c|publication|no"
    assert dw.tick(s, at)["packages"] == 0  # not packed twice


def test_reminders_then_expired_and_back_to_reserve(s: Session, world: dict[str, Any]) -> None:
    dw.tick(s, START - timedelta(hours=2))
    assert dw.tick(s, TARGET + timedelta(minutes=1))["due"] == 1
    assert dw.tick(s, TARGET + timedelta(minutes=2))["due"] == 0  # once
    assert dw.tick(s, END - timedelta(minutes=29))["closing"] == 1
    assert dw.tick(s, END + timedelta(minutes=1))["expired"] == 1
    texts = outbox(s)
    assert any("⏰ Time to post" in t for t in texts) and any("⚠️ The window closes" in t for t in texts)
    assert any("❌ Not posted, the video is back in stock" in t for t in texts)
    nxt = PlanSlot(
        character_id=world["slot"].character_id,
        account_id=world["acc"].id,
        date=DAY + timedelta(days=1),
        index=0,
        window=world["slot"].window,
        target_at=TARGET + timedelta(days=1),
        deadline=START + timedelta(hours=21),
        format="video",
        tier="free",
        status="open",
    )
    s.add(nxt)
    s.flush()
    assert [a.id for a in plan.reserve(s, nxt, END + timedelta(minutes=5))] == [world["asset"].id]


def test_post_found_by_caption_and_bypass(s: Session, world: dict[str, Any]) -> None:
    sc = world["sc"]
    dw.tick(s, START - timedelta(hours=2))
    sc.add("old1", START - timedelta(days=3), "old post")  # before watching started — not ours
    sc.add("p1", TARGET + timedelta(minutes=7), CAPTION + " #afterwork #fyp #dance")
    sc.add("p2", TARGET + timedelta(minutes=30), "random vlog", dur_ms=40000)
    at = TARGET + timedelta(minutes=40)
    assert aworker.tick(s, at, sc)["feed:window"] == 1
    out = dw.tick(s, at)
    assert out["posted"] == 1 and out["bypass"] == 1
    pub = pub_of(s, world["slot"])
    assert pub.status == "posted" and pub.platform_post_id == "p1" and not pub.posted_late
    assert pub.detected_by == "feed" and pub.post_url.endswith("/video/p1")
    other = s.scalar(select(Publication).where(Publication.platform_post_id == "p2"))
    assert other.slot_id is None and other.texts["bypass"] is True
    assert s.scalar(select(Publication).where(Publication.platform_post_id == "old1")) is None
    assert any("✅ Posted" in t for t in outbox(s))
    assert dw.tick(s, at + timedelta(minutes=15))["posted"] == 0  # not linked twice


def test_changed_caption_matched_by_duration_and_late(s: Session, world: dict[str, Any]) -> None:
    sc = world["sc"]
    dw.tick(s, START - timedelta(hours=2))
    dw.tick(s, END + timedelta(minutes=1))  # the window passed — expired
    sc.add("p9", END + timedelta(hours=2), "totally new words", dur_ms=15400)
    at = END + timedelta(hours=2, minutes=30)
    s.add(Snapshot(subject_type="account", subject_id=world["acc"].id, taken_at=at - timedelta(hours=1), values={}))
    s.flush()
    assert aworker.tick(s, at, sc)["feed:waiting"] == 1  # after the window: the feed hourly
    dw.tick(s, at)
    pub = pub_of(s, world["slot"])
    assert pub.status == "posted" and pub.posted_late and pub.platform_post_id == "p9"
    assert any("matched by time and length" in t for t in outbox(s))


def test_skip_bad_archives_busy_keeps_in_reserve(s: Session, world: dict[str, Any]) -> None:
    dw.tick(s, START - timedelta(hours=2))
    pub = pub_of(s, world["slot"])
    d = Decision(
        subject_type="publication", subject_id=str(pub.id), gate="publication", verdict="reject", reasons=["bad"]
    )
    s.add(d)
    s.flush()
    s.add(
        TelegramInbox(
            update_id=next(updates), kind="callback", module="distributor", action="decision", payload=str(d.id)
        )
    )
    s.flush()
    dw.tick(s, START - timedelta(hours=1))
    assert pub.status == "skipped" and pub.skip_reason == "Do not post this video"
    assert world["asset"].status == "approved"  # the Producer owns the result status
    nxt = PlanSlot(
        character_id=world["slot"].character_id,
        account_id=world["acc"].id,
        date=DAY + timedelta(days=1),
        index=0,
        window=world["slot"].window,
        target_at=TARGET + timedelta(days=1),
        deadline=START + timedelta(hours=21),
        format="video",
        tier="free",
        status="open",
    )
    s.add(nxt)
    s.flush()
    assert plan.reserve(s, nxt, START) == []  # "do not post" does not go back to stock
    assert dw.tick(s, END + timedelta(minutes=1))["expired"] == 0  # a skipped one gets no reminders


def test_posted_command_checks_link(s: Session, world: dict[str, Any]) -> None:
    sc = world["sc"]
    dw.tick(s, START - timedelta(hours=2))
    sc.add("p5", TARGET + timedelta(minutes=3), CAPTION)
    url = "https://www.tiktok.com/@mila_t/video/p5"
    s.add(TelegramInbox(update_id=next(updates), kind="message", module="distributor", action="posted", payload=url))
    s.flush()
    dw.tick(s, TARGET + timedelta(minutes=5), client=sc)
    pub = pub_of(s, world["slot"])
    assert pub.status == "posted" and pub.detected_by == "owner_link" and sc.calls == ["video"]
    s.add(TelegramInbox(update_id=next(updates), kind="message", module="distributor", action="posted", payload="hi"))
    s.flush()
    dw.tick(s, TARGET + timedelta(minutes=6), client=sc)
    assert any("Send it like this: /posted" in t for t in outbox(s))


def test_snapshot_schedule_interpolation_and_report(s: Session, world: dict[str, Any]) -> None:
    sc = world["sc"]
    dw.tick(s, START - timedelta(hours=2))
    posted = TARGET + timedelta(minutes=5)
    sc.add("p1", posted, CAPTION, views=100)
    aworker.tick(s, TARGET + timedelta(minutes=20), sc)
    dw.tick(s, TARGET + timedelta(minutes=20))
    pub = pub_of(s, world["slot"])
    assert pub.status == "posted"
    assert aworker.interval(timedelta(hours=2)) == timedelta(hours=1)
    assert aworker.interval(timedelta(days=3)) == timedelta(days=1)
    assert aworker.interval(timedelta(days=10)) == timedelta(days=7)
    assert aworker.interval(timedelta(days=31)) is None
    later = posted + timedelta(hours=30)  # outside the window: measured because a day step passed
    sc.items[0]["statistics"]["play_count"] = 3100
    assert not aworker.in_window(world["acc"], later) and aworker.due(s, pub, later)
    assert aworker.tick(s, later, sc)["feed:snapshots"] == 1
    v24 = feed.views_at(s, "p1", posted, 24)
    assert v24 is not None and 2000 < v24 < 3100  # between the measurements 100 and 3100
    assert not aworker.due(s, pub, later + timedelta(hours=1))
    accs = s.scalars(select(Snapshot).where(Snapshot.subject_type == "account")).all()
    assert len(accs) == 2 and accs[-1].values["followers"] == 240  # the account — once a day
    text = areport.posts_text(s, datetime(2026, 11, 29, 9, 0, tzinfo=UTC))
    assert "plan done 1 of 1" in text and "at 24 h" in text and "@mila_t: 240 followers" in text


def test_deleted_post_alerts(s: Session, world: dict[str, Any]) -> None:
    sc = world["sc"]
    dw.tick(s, START - timedelta(hours=2))
    sc.add("p1", TARGET, CAPTION)
    aworker.tick(s, TARGET + timedelta(minutes=10), sc)
    dw.tick(s, TARGET + timedelta(minutes=10))
    pub = pub_of(s, world["slot"])
    sc.items = []  # the post is gone from the feed and by link too
    sc.videos["p1"] = None
    out = aworker.tick(s, TARGET + timedelta(hours=2), sc)
    assert out["post:gone"] == 1 and pub.texts["deleted_at"]
    assert s.scalar(select(Event).where(Event.kind == "post_gone"))


def test_story_package_says_text_is_burned_and_sound_to_pick(s: Session, world: dict[str, Any]) -> None:
    job = s.get(Job, world["asset"].job_id)
    job.recipe_id = "story_one_donor"  # a story from shots without a donor link: the text is burned in, no sound
    idea = world["idea"]
    idea.recipe_id, idea.exemplar_id = "story_one_donor", None  # no example video
    world["slot"].texts = {**world["slot"].texts, "sound_note": "slow r&b with a heavy drop"}
    s.flush()
    dw.tick(s, START - timedelta(hours=20))
    folder = Path(pub_of(s, world["slot"]).package_path)
    assert "The text is already on the video" in (folder / "text_on_screen.txt").read_text(encoding="utf-8")
    sound = (folder / "sound.txt").read_text(encoding="utf-8")
    assert "The video has no sound" in sound and "slow r&b with a heavy drop" in sound
    post = (folder / "post.txt").read_text(encoding="utf-8")
    assert "the text is already on the video — do not add" in post and "sound — pick by sound.txt" in post


def test_one_donor_story_package_takes_donor_sound(s: Session, world: dict[str, Any]) -> None:
    """A story from one donor: the text is burned in, the sound is the donor's, by link."""
    donor = Exemplar(platform="tiktok", post_id="don1", url="https://www.tiktok.com/@d/video/don1", author="d",
                     kind="video", status="in_library",
                     sound={"id": "7600000000000000002", "track": "original sound - d", "song": None})  # fmt: skip
    s.add(donor)
    s.flush()
    shot = Shot(exemplar_id=donor.id, t0=3.24, t1=6.0)
    s.add(shot)
    s.flush()
    job = s.get(Job, world["asset"].job_id)
    job.recipe_id = "story_one_donor"
    job.params = {"story": {"exemplar_id": donor.id, "url": donor.url}, "shots": [{"n": 1, "donors": [shot.id]}]}
    s.flush()
    dw.tick(s, START - timedelta(hours=20))
    folder = Path(pub_of(s, world["slot"]).package_path)
    sound = (folder / "sound.txt").read_text(encoding="utf-8")
    assert "original-sound-d-7600000000000000002" in sound and f"Example video: {donor.url}" in sound
    assert "Sound start: 3.2 s" in sound  # the sound starts where the first donor shot starts
    assert "The text is already on the video" in (folder / "text_on_screen.txt").read_text(encoding="utf-8")
    post = (folder / "post.txt").read_text(encoding="utf-8")
    assert "sound — by the link in sound.txt" in post and "the text is already on the video — do not add" in post


def test_package_job_schedules_us_evening(s: Session, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """An approved test video goes to a package by command; the slot is the US evening, the post is scheduled; the
    donor sound by link from zero; Reels with the same files; the second video — the next evening."""
    link = "https://vt.tiktok.com/ZSdemo001/"
    monkeypatch.setattr(package, "donor_url", lambda job: link if job and (job.params or {}).get("item") else None)
    jobs = []
    for item in ("full2", "full1"):
        video = world["tmp"] / f"{item}.mp4"
        video.write_bytes(b"\x00" * 32)
        job = Job(character_id=world["acc"].character_id, recipe_id="video_by_example", recipe_version="v1",
                  purpose="test", params={"item": item})  # fmt: skip
        s.add(job)
        s.flush()
        s.add(
            Asset(
                character_id=job.character_id,
                job_id=job.id,
                kind="video",
                path=str(video),
                final=True,
                status="approved",
            )
        )
        s.flush()
        jobs.append(job)
    at = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)  # 05:00 ET
    pub = dw.package_job(s, jobs[0].id, at, "late shift, finally home", ["fyp", "ai"])
    slot = s.get(PlanSlot, pub.slot_id)
    assert slot.date == DAY and slot.index == dw.EXTRA_INDEX and slot.window["scheduled"] is True
    assert slot.target_at == datetime(2026, 11, 29, 1, 0, tzinfo=UTC) and slot.status == "assigned"
    folder = Path(pub.package_path)
    sound = (folder / "sound.txt").read_text(encoding="utf-8")
    assert f"Donor sound: {link}" in sound and "Sound — from the start" in sound
    post = (folder / "post.txt").read_text(encoding="utf-8")
    assert "scheduled post for 28.11 20:00 ET (29.11 02:00 your time)" in post
    assert '"Schedule"' in post and "sound — by the link in sound.txt" in post
    assert "No caption" not in post
    assert (folder / "caption.txt").read_text(encoding="utf-8") == "late shift, finally home"
    assert "AI-generated profile" in (folder / "reels.txt").read_text(encoding="utf-8")
    assert dw.package_job(s, jobs[0].id, at).id == pub.id  # a repeat gives the same package
    second = s.get(PlanSlot, dw.package_job(s, jobs[1].id, at).slot_id)
    assert second.date == DAY + timedelta(days=1)  # one scheduled post per evening
    assert "No caption" in (Path(pub_of(s, second).package_path) / "post.txt").read_text(encoding="utf-8")
    world["asset"].status = "rejected"
    with pytest.raises(ValueError, match="no approved"):
        dw.package_job(s, world["asset"].job_id, at)


def test_auto_gate_video_gets_veto_button(s: Session, world: dict[str, Any]) -> None:
    """A video passed the gate without 👍 — the package notification has ⛔ "Do not post" in one tap (reason bad)."""
    world["asset"].tech = {"auto_gate": True}
    s.flush()
    dw.tick(s, START - timedelta(hours=20))
    card = s.scalar(select(TelegramOutbox).where(TelegramOutbox.module == "distributor"))
    assert card.buttons[0][0] == {"text": "⛔ Do not post", "data": "c|publication|r|bad"}
    assert card.buttons[1][0]["data"] == "c|publication|no" and "without your 👍" in card.text
