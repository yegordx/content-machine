"""Repeat ideas — the main path of the machine: one library video repeated whole by the character.

1. The library: the Researcher marks which videos the `video_by_example` recipe and its generators can make
   (`exemplars.producibility`: one person, the face visible, 6–20 s, no cuts, a still camera, upright …).
2. The pick: of those, a video whose person is close to the character (`core.looks.compatibility`: gender and skin
   tone, then hair, build and hair tone), fit for a repeat (`donor_ok`) and never used as a donor before. The closest
   comes first.

   A repeat keeps the donor's motion, room, outfit and sound, so the pick is on the safe side by default: only an
   adult, nothing explicit, no school setting, an outfit the channel's dress code allows, and no one's own voice —
   music, a lip-synced (trending) sound or silence (`brain.repeat.audio`; add `speech` and `singing` only if you
   have the right to reuse a person's voice).
3. The idea is approved at once — there is no idea card. The dispatcher puts it into the open slot with the nearest
   deadline and creates the job: trim → frame → **owner card: the frame** → Wan → checks → final → **owner card: the
   finished video** → the slot → the Distributor's post package.

Why a whole video and not a story cut from shots: one frame and one Wan run have no seams, the timing matches the
original and the donor sound stays on the lips. Stories (scriptwriter + critic + montage) stay in the code as an
experiment, switched off (`director.remake.ideas`).

python -m brain repeat [n] — make n repeat ideas now.
"""

import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from brain import plan
from brain.ideas import character
from core import clock, status
from core.knowledge import knowledge
from core.looks import compatibility
from core.models import Exemplar, Idea, Job, PlanSlot

MODULE = "brain"
KIND = "repeat"
RECIPE = "video_by_example"
CYRILLIC = re.compile("[Ѐ-ӿ]")
WORDS_AUDIO = ("speech", "lipsync", "singing")
SAFE_AUDIO = ("music", "lipsync", "none")  # no one's own voice in the repeat (brain.repeat.audio)


def _cfg() -> dict[str, Any]:
    return knowledge().settings.brain.get("repeat") or {}


def language_ok(ex: Exemplar) -> bool:
    """The donor sound stays in the video: speech in a channel language or no words; the caption not in Cyrillic."""
    letters = [c for c in ex.caption or "" if c.isalpha()]
    if letters and sum(bool(CYRILLIC.match(c)) for c in letters) / len(letters) > 0.3:
        return False
    audio = ex.sem().get("audio") or {}
    lang = str(audio.get("language") or "none").lower()
    return not (audio.get("kind") in WORDS_AUDIO and lang not in (*_cfg().get("languages", ["english"]), "none"))


def audio_ok(ex: Exemplar) -> bool:
    """The donor sound stays in the repeat: by default only music, a lip-synced sound or none — not a person's own
    speech or singing. Unknown — no."""
    kind = (ex.sem().get("audio") or {}).get("kind")
    return kind in (_cfg().get("audio") or SAFE_AUDIO)


def donor_ok(ex: Exemplar, dress_code: str | None = None) -> bool:
    """A video fit for a repeat: one adult, nothing explicit, no school setting, an outfit within the dress code (the
    donor's clothes stay), the sound (`audio_ok`) and the language, no on-screen text, no mirror (a phone in the hand
    with no phone in the reflection cannot be generated right), not sideways, with sound."""
    sem, t = ex.sem(), ex.tech or {}
    text = f"{sem.get('summary', '')} {sem.get('what_happens', '')}".lower()
    outfit = sem.get("outfit_level")
    return (
        language_ok(ex)
        and audio_ok(ex)
        and not sem.get("explicit")
        and not sem.get("school_context")
        and (dress_code is None or not outfit or knowledge().taxonomy.allowed(outfit, dress_code))
        and sem.get("age_group") in ("young_adult", "adult")
        and sem.get("people") in (1, None)
        and sem.get("text_on_screen") in ("none", None)
        and "mirror" not in text
        and "reflection" not in text
        and not t.get("rotation")
        and t.get("has_audio") is not False
    )


def used(s: Session) -> set[int]:
    """Videos that already were a donor: repeat ideas and every `video_by_example` job, tests included."""
    ids = set(s.scalars(select(Idea.exemplar_id).where(Idea.recipe_id == RECIPE, Idea.exemplar_id.is_not(None))))
    videos = set()
    for params in s.scalars(select(Job.params).where(Job.recipe_id == RECIPE)):
        if (params or {}).get("exemplar_id"):
            ids.add(int(params["exemplar_id"]))
        if v := ((params or {}).get("inputs") or {}).get("video"):
            videos.add(v)
    if videos:
        ids |= set(s.scalars(select(Exemplar.id).where(Exemplar.files["video"].astext.in_(videos))))
    return ids


def pick(s: Session, n: int = 1) -> list[tuple[Exemplar, float]]:
    """Library videos for a repeat, the closest to the character first."""
    from brain import dress

    ch = character(s)
    card = ch.card
    code = dress.level(s, dress.main_account(s, ch.id))
    done = used(s)
    found = []
    q = select(Exemplar).where(Exemplar.status == "in_library", Exemplar.producibility[RECIPE]["ok"].astext == "true")
    for ex in s.scalars(q):
        if ex.id in done or not donor_ok(ex, code):
            continue
        comp = compatibility(card, ex.sem())
        if comp > 0:
            found.append((-comp, ex.id, ex))
    return [(ex, -c) for c, _, ex in sorted(found)[:n]]


def propose(s: Session, ex: Exemplar, comp: float, at: datetime | None = None) -> Idea:
    """A repeat idea, approved at once: the first owner card is the character frame."""
    at = at or clock.now()
    ch = character(s)
    sem = ex.sem()
    idea = Idea(
        character_id=ch.id,
        platform="tiktok",
        origin="trend",
        exemplar_id=ex.id,
        recipe_id=RECIPE,
        recipe_version=knowledge().version(f"recipes/{RECIPE}.yaml"),
        card_version=ch.version,
        content={
            "kind": KIND,
            "title": f"repeat of @{ex.author}",
            "concept": sem.get("summary") or "",
            "source": {"exemplar_id": ex.id, "url": ex.url, "author": ex.author},
        },
        score_snapshot={"compatibility": round(comp, 3)},
        llm={},
        expires_at=at + timedelta(days=3),
        status="draft",
    )
    status.created(s, idea, MODULE, f"repeat of exemplar {ex.id}")
    status.move(s, idea, "proposed", MODULE)
    status.move(s, idea, "approved", MODULE, "repeat: no idea card — the first owner card is the frame")
    return idea


def job_for(s: Session, idea: Idea) -> Job:
    """The Producer job of a repeat idea: the recipe with a snapshot of the character."""
    from producer.inputs import character_inputs

    ex = s.get(Exemplar, idea.exemplar_id)
    light = ((ex.semantics or {}).get("full") or {}).get("light")
    inputs = {**character_inputs(s, idea.character_id, light), "video": (ex.files or {}).get("video")}
    inputs["seed"] = int(inputs["seed"]) + ex.id
    job = Job(
        character_id=idea.character_id,
        idea_id=idea.id,
        recipe_id=RECIPE,
        recipe_version=idea.recipe_version,
        purpose="production",
        params={"inputs": inputs, "exemplar_id": ex.id},
    )
    status.created(s, job, MODULE, f"repeat idea {idea.id}")
    return job


def tick(s: Session, at: datetime | None = None) -> int:
    """One repeat idea when the slots need one (brain.plan.ideas_needed), at most brain.repeat.per_day a day."""
    if not _cfg().get("enabled"):
        return 0
    at = at or clock.now()
    day = clock.local(at).replace(hour=0, minute=0, second=0, microsecond=0)
    today = s.scalar(
        select(func.count()).select_from(Idea).where(Idea.created_at >= day, Idea.content["kind"].astext == KIND)
    )
    if today >= int(_cfg().get("per_day", 6)):
        return 0
    taken = select(PlanSlot.idea_id).where(PlanSlot.idea_id.is_not(None))
    waiting = s.scalar(
        select(func.count())
        .select_from(Idea)
        .where(Idea.status == "approved", Idea.content["kind"].astext == KIND, ~Idea.id.in_(taken))
    )
    if plan.ideas_needed(s, at) - waiting <= 0:
        return 0
    found = pick(s, 1)
    if not found:
        return 0
    propose(s, *found[0], at)
    return 1
