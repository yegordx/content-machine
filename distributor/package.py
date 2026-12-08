"""Package folder: everything for a post in one place; the folder name is the posting time.

storage/packages/<character>/<channel>/<YYYY-MM-DD>/
  plan.txt                         all posts of the day: time, recipe, folder, status
  19-00_story_one_donor_123/       HH-MM — when to post, in the owner's time zone
    01.mp4  caption.txt  hashtags.txt  sound.txt  text_on_screen.txt  post.txt  reels.txt
"""

import re
import shutil
import subprocess
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import clock
from core.knowledge import knowledge
from core.models import Account, Asset, Character, Exemplar, Idea, Job, PlanSlot, Publication, Shot
from core.settings import ROOT

PACKAGES = ROOT / "storage" / "packages"
STATUS_TEXT = {
    "ready": "packed",
    "notified": "waiting to be posted",
    "posted": "posted ✓",
    "skipped": "skipped",
    "expired": "not posted — back in stock",
}


def window_bounds(slot: PlanSlot) -> tuple[datetime, datetime]:
    """The slot window in UTC: window times are in the audience's time zone, the date is the slot date."""
    w = slot.window or {}
    tz = ZoneInfo(w.get("timezone") or "UTC")
    start = datetime.combine(slot.date, time.fromisoformat(w["start"]), tzinfo=tz).astimezone(UTC)
    end = datetime.combine(slot.date, time.fromisoformat(w["end"]), tzinfo=tz).astimezone(UTC)
    return start, end


def hhmm(at: datetime, tz: ZoneInfo | None = None) -> str:
    return clock.local(at, tz).strftime("%H:%M")


def scheduled(slot: PlanSlot) -> bool:
    """An audience-evening slot: the audience's prime time is night for the owner, so the post is scheduled in TikTok
    Studio."""
    return bool((slot.window or {}).get("scheduled"))


def when_text(slot: PlanSlot, acc: Account) -> str:
    """ "28.11, post at 19:00 your time (13:00 ET), window until 21:00"."""
    aud = ZoneInfo(acc.timezone)
    _, end = window_bounds(slot)
    code = "ET" if acc.timezone == "America/New_York" else acc.timezone
    if scheduled(slot):
        return (
            f"scheduled post for {clock.local(slot.target_at, aud):%d.%m %H:%M} {code} "
            f"({clock.local(slot.target_at):%d.%m %H:%M} your time) — schedule it in advance in TikTok Studio"
        )
    return (
        f"{clock.local(slot.target_at):%d.%m}, post at {hhmm(slot.target_at)} your time "
        f"({hhmm(slot.target_at, aud)} {code}), window until {hhmm(end)}"
    )


STORY_RECIPES = ("story_one_donor",)  # stories: the text is burned in, the video has no sound of its own


def source_of(s: Session, slot: PlanSlot, asset: Asset) -> tuple[Idea | None, Job | None, Exemplar | None]:
    """The idea, job and exemplar of a video. For a one-donor story the exemplar is the donor itself: its sound goes to
    the package."""
    job = s.get(Job, asset.job_id) if asset.job_id else None
    idea_id = slot.idea_id or (job.idea_id if job else None)
    idea = s.get(Idea, idea_id) if idea_id else None
    donor = ((job.params or {}).get("story") or {}).get("exemplar_id") if job else None
    eid = (donor if job and job.recipe_id == "story_one_donor" else None) or (idea.exemplar_id if idea else None)
    ex = s.get(Exemplar, int(eid)) if eid else None
    return idea, job, ex


def sound_start(s: Session, job: Job | None) -> float:
    """From which second the donor's sound starts: a one-donor story starts at the first shot taken — the sound starts
    there too, so the motion matches the music. A video by example repeats the whole donor — from zero."""
    if job is None or job.recipe_id != "story_one_donor":
        return 0.0
    shots = (job.params or {}).get("shots") or []
    first = (shots[0].get("donors") or [None])[0] if shots else None
    shot = s.get(Shot, int(first)) if first else None
    return round(shot.t0, 1) if shot else 0.0


def donor_url(job: Job | None) -> str | None:
    """A donor link for a job without a library exemplar (a benchmark item)."""
    item = (job.params or {}).get("item") if job else None
    if not item:
        return None
    for b in knowledge().benchmarks.values():
        for i in b.items:
            if i.id == item:
                return getattr(i, "link", None)
    return None


def texts_for(slot: PlanSlot, idea: Idea | None) -> dict[str, Any]:
    """The brain writes the texts for the channel (slot.texts); older slots take them from the idea."""
    c = slot.texts or (idea.content if idea else {}) or {}
    return {k: c.get(k) for k in ("caption", "hashtags", "text_on_screen", "sound_note", "outfit") if c.get(k)}


def sound_link(sound: dict[str, Any]) -> str | None:
    if not sound or not sound.get("id"):
        return None
    slug = re.sub(r"[^a-z0-9]+", "-", (sound.get("track") or "sound").lower()).strip("-") or "sound"
    return f"https://www.tiktok.com/music/{slug}-{sound['id']}"


def duration(path: Path) -> float | None:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True,
        text=True,
    )
    try:
        return round(float(r.stdout.strip()), 2)
    except ValueError:
        return None


def folder_of(slot: PlanSlot, acc: Account, recipe: str) -> Path:
    local = clock.local(slot.target_at)
    return PACKAGES / acc.character_id / acc.channel / f"{local:%Y-%m-%d}" / f"{local:%H-%M}_{recipe}_{slot.id}"


def write_files(
    folder: Path,
    asset: Asset,
    texts: dict[str, Any],
    ex: Exemplar | None,
    post_text: str,
    story: bool = False,
    start_s: float = 0.0,
    donor: str | None = None,
) -> None:
    """story — a story from shots: the text is already burned in, the video has no sound — the owner picks the sound.
    start_s — the second the donor's sound starts; donor — a link to a donor that is not in the library."""
    folder.mkdir(parents=True, exist_ok=True)
    src = Path(asset.path)
    shutil.copy2(src, folder / f"01{src.suffix.lower()}")
    (folder / "caption.txt").write_text(texts.get("caption", ""), encoding="utf-8")
    tags = " ".join("#" + str(h).lstrip("#") for h in texts.get("hashtags") or [])
    (folder / "hashtags.txt").write_text(tags, encoding="utf-8")
    sound = (ex.sound if ex else None) or {}
    # a sound lives on its own platform: an Instagram sound cannot be moved to TikTok by link
    link = sound_link(sound) if ex is None or ex.platform == "tiktok" else None
    lines = []
    if not link and sound.get("track") and not sound.get("original") and ex is not None and ex.platform != "tiktok":
        lines += [
            f"Exemplar sound ({ex.platform}): {sound.get('track')} — {sound.get('artist') or '?'}",
            "Find this track by name in the TikTok sound library; if it is not there — keep the video's sound.",
        ]
    elif link:
        name = sound.get("track") or "sound"
        if sound.get("song"):
            name = f"{sound['song'].get('title')} — {sound['song'].get('artist')} ({name})"
        lines += [f"Sound: {name}", f"Link: {link}", "Add the sound by link, original volume — 0."]
        lines.append(start_line(start_s))
    elif donor:
        lines += [
            f"Donor sound: {donor}",
            'Open the video → the sound icon at the bottom → "Use this sound" → upload 01.mp4; original volume — 0.',
            start_line(start_s),
        ]
    elif story:
        lines.append("The video has no sound — pick a track from the TikTok library for the mood in the note below.")
    else:
        lines.append("The video has its own sound, no separate sound needed.")
    if ex or donor:
        lines.append(f"Example video: {ex.url if ex else donor}")
    if texts.get("sound_note"):
        lines.append(f"Brain's note: {texts['sound_note']}")
    (folder / "sound.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    tos = texts.get("text_on_screen") or ""
    if story:  # a story from shots: the text is already burned in
        first = f"(in the first shot: {tos})\n" if tos else ""
        on_screen = "The text is already on the video — nothing to add.\n" + first
        (folder / "text_on_screen.txt").write_text(on_screen, encoding="utf-8")
    else:
        where = "Where: at the top or bottom of the frame, not over the face and hands.\n"
        (folder / "text_on_screen.txt").write_text(
            f"{tos}\n\n{where}" if tos else "No text on the frame.\n",
            encoding="utf-8",
        )
    (folder / "post.txt").write_text(post_text, encoding="utf-8")
    (folder / "reels.txt").write_text(REELS, encoding="utf-8")


def start_line(start_s: float) -> str:
    if start_s < 0.5:
        return "Sound — from the start, as in the donor."
    return (
        f'Sound start: {start_s:.1f} s — in TikTok "Trim" the sound to this second: so the motion matches '
        "the donor's music."
    )


REELS = """Instagram Reels — the same video with the same files.

Profile (once): a separate profile for the character, with "AI-generated profile" in the bio.

Checklist:
[ ] video 01.mp4
[ ] caption — from caption.txt, hashtags from hashtags.txt — at the end of the caption
[ ] sound — a TikTok link does not work in Instagram: find the same track in the Instagram audio library by the name in
sound.txt;
    if it is not there — keep the video's sound
[ ] text — as in TikTok (if it is on the video, add nothing)
[ ] "Advanced settings" → "Add AI label" (AI info) — on
"""


SCHEDULE_HINT = [
    "Scheduled post (the audience's evening, night for you):",
    '[ ] tiktok.com/tiktokstudio/upload → upload 01.mp4 → "Schedule" → the date and time above',
    '[ ] sound — from sound.txt: in Studio "Edit" → "Sounds", search by name; the "Use this sound" link',
    '    opens the app — it has "Schedule" too. If it does not work — the video\'s sound',
    "[ ] in the morning check the post: is the sound there? Send /posted <link> to the bot",
]


def post_text(slot: PlanSlot, acc: Account, ch: Character, recipe: str, has_sound: bool, story: bool = False) -> str:
    rules = knowledge().channels[acc.channel].rules or {}
    lines = [
        f"{ch.name} · {acc.platform} @{acc.handle} · {recipe}",
        when_text(slot, acc),
        "",
        "Checklist:",
        "[ ] video 01.mp4",
        "[ ] caption — all of caption.txt, hashtags from hashtags.txt — at the end of the caption",
        "[ ] sound — by the link in sound.txt, original volume 0"
        if has_sound
        else ("[ ] sound — pick by sound.txt (the video has no sound)" if story else "[ ] sound — keep its own"),
        "[ ] the text is already on the video — do not add"
        if story
        else "[ ] text on the frame — from text_on_screen.txt, not over the face",
    ]
    if rules.get("ai_label") == "required":
        lines.append('[ ] the "AI-generated content" label — on')
    if scheduled(slot):
        lines += ["", *SCHEDULE_HINT]
    lines += ["", "The machine finds the post in the feed. If not — /posted <link> in the bot.", "Reels — reels.txt."]
    return "\n".join(lines) + "\n"


def write_plan(s: Session, acc: Account, day_folder: Path) -> None:
    """plan.txt of the day: all packages of the account in this day folder, by time."""
    pubs = s.scalars(
        select(Publication)
        .where(Publication.account_id == acc.id, Publication.package_path.startswith(str(day_folder), autoescape=True))
        .order_by(Publication.package_path)
    ).all()
    aud = ZoneInfo(acc.timezone)
    lines = [f"Plan {acc.platform} @{acc.handle} for {day_folder.name}", ""]
    for p in pubs:
        slot = s.get(PlanSlot, p.slot_id) if p.slot_id else None
        if slot is None:
            continue
        when = f"{hhmm(slot.target_at)} ({hhmm(slot.target_at, aud)} ET)"
        lines.append(f"{when} · {Path(p.package_path).name} · {STATUS_TEXT.get(p.status, p.status)}")
    day_folder.mkdir(parents=True, exist_ok=True)
    (day_folder / "plan.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def build(s: Session, slot: PlanSlot, at: datetime) -> Publication | None:
    """A package for a slot with an approved final result. Never packed twice (a publication is unique per slot)."""
    asset = s.get(Asset, slot.asset_id)
    if asset is None or not asset.final or asset.status != "approved" or not Path(asset.path).exists():
        return None
    acc, ch = s.get(Account, slot.account_id), s.get(Character, slot.character_id)
    idea, job, ex = source_of(s, slot, asset)
    recipe = (idea.recipe_id if idea else None) or (job.recipe_id if job else None) or slot.format
    texts = texts_for(slot, idea)
    folder = folder_of(slot, acc, recipe)
    donor = None if ex else donor_url(job)
    has_sound = bool(sound_link((ex.sound if ex else None) or {})) and (ex is None or ex.platform == "tiktok")
    has_sound = has_sound or bool(donor)
    story = bool(job and job.recipe_id in STORY_RECIPES)  # a story: the text is burned in, no sound of its own
    post = post_text(slot, acc, ch, recipe, has_sound, story)
    if not texts.get("caption"):  # a package by command without a caption: the caption is up to the owner
        post += "\n⚠ No caption — write your own, in one line, into caption.txt and the post.\n"
    write_files(folder, asset, texts, ex, post, story, sound_start(s, job), donor)
    texts["duration_s"] = duration(Path(asset.path))
    pub = Publication(
        slot_id=slot.id,
        account_id=acc.id,
        character_id=slot.character_id,
        asset_ids=[asset.id],
        package_path=str(folder),
        texts=texts,
        status="ready",
    )
    return pub
