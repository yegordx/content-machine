"""Ideas before any spending, and a story from ONE donor: a breakout video of another author or the character's life
→ 15–20 real donor videos (hard filters by fields, then closeness) → the scriptwriter picks one and writes the video
fields → the critic's yes/no on 8 questions, one return → an idea: the donor's shots in order and the price → a card
to the owner → 👍 → a story_one_donor job in a slot. A donor is not repeated for 30 days."""

from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from brain import critic, dispatcher, donors
from brain import ideas as creative
from core import clock, status, vectors
from core.knowledge import knowledge
from core.models import (
    Account,
    Character,
    Exemplar,
    Job,
    PlanSlot,
    Shot,
    TelegramInbox,
    TelegramOutbox,
)
from producer import engine
from studio import migrate

ids = count(80_000)
LOOK = {"gender": "female", "age_group": "young_adult", "skin_tone": "light", "hair_length": "long", "build": "slim"}
YES = {q: {"ok": True, "why": "yes"} for q in critic.QUESTIONS}


def no(q: str, why: str) -> dict[str, Any]:
    return {**YES, q: {"ok": False, "why": why}}


@pytest.fixture
def mila(s: Session, monkeypatch: pytest.MonkeyPatch) -> Character:
    if not s.get(Character, "mila"):
        migrate.import_character(s, migrate.load_seed("mila"))
    monkeypatch.setattr(vectors, "embed_texts", lambda t, dev=None: [[0.0] * 1024 for _ in t])
    monkeypatch.setattr(vectors, "save", lambda *a, **k: None)
    return s.get(Character, "mila")


def library(
    s: Session, tmp: Path, plans: int = 2, look: dict | None = None, people: int = 1, wan: bool = True
) -> Exemplar:
    """A library video with `plans` ready shots — a story donor."""
    k = next(ids)
    ex = Exemplar(
        platform="tiktok", post_id=f"lib{k}", url=f"https://www.tiktok.com/@her/video/{k}", author="her", kind="video",
        status="in_library", semantics={"lite": {**LOOK, **(look or {})}},
        sound={"id": "7600000000000000001", "track": "original sound - her", "song": None},
    )  # fmt: skip
    s.add(ex)
    s.flush()
    for i in range(plans):
        f = tmp / f"shot{k}_{i}.mp4"
        f.write_bytes(b"\x00")
        sem = {"people": people, "action": f"she turns to the mirror {i}", "place": "bedroom", "framing": "medium",
               "light": "window", "energy": "low", "looks_at_camera": i == 0, "outfit_level": "regular"}  # fmt: skip
        s.add(Shot(exemplar_id=ex.id, t0=i * 3.0, t1=i * 3.0 + 2.5, file=str(f), status="ready", semantics=sem,
                   producibility={"shot_video": {"ok": wan}}))  # fmt: skip
    s.flush()
    return ex


def shots_of(s: Session, ex: Exemplar) -> list[Shot]:
    return list(s.scalars(select(Shot).where(Shot.exemplar_id == ex.id).order_by(Shot.t0)))


def script_for(ex: Exemplar, **over: Any) -> dict[str, Any]:
    return {
        "title": "the mirror check", "mechanism": "she checks the mirror, text flips it", "why": "payoff at the end",
        "donor": ex.id, "world": "her bedroom", "outfit": "white ribbed tank top, light-wash jeans", "makeup": "light",
        "light": "window on the left", "hooks": ["pov: he said 5 minutes", "ready for nothing", "the 5 min lie"],
        "texts": ["pov: he said 5 minutes"], "caption": "always ready 🤍", "hashtags": ["#pov", "grwm"], "series": "",
        **over,
    }  # fmt: skip


def gem(scripts: dict | list[dict], critics: list[dict] | None = None):  # noqa: ANN201
    """A fake Gemini: for the critic schema — critic answers in turn, for the rest — scripts in turn (the last one
    repeats)."""
    calls: list[str] = []
    scripts = list(scripts) if isinstance(scripts, list) else [scripts]
    crits = list(critics or [YES])

    def call(module: str, model: str, parts: list, schema: dict, *a: Any, **kw: Any) -> tuple[Any, float, dict]:
        calls.append(parts[0]["text"])
        if "one_world" in schema["properties"]:
            return (crits.pop(0) if len(crits) > 1 else crits[0]), 0.01, {}
        return (scripts.pop(0) if len(scripts) > 1 else scripts[0]), 0.02, {}

    return call, calls


def breakdown(s: Session, tmp: Path, owner: bool = False, x: float = 5.0) -> Exemplar:
    """A breakdown of another author's breakout video — a source of mechanics (not a donor: it has no shots)."""
    video = tmp / f"orig{next(ids)}.mp4"
    video.write_bytes(b"\x00")
    shots = [{"t0": 0, "t1": 2, "people": 1, "place": "car", "what": "she poses"}] * 2
    tech = {"spike": {"x": x}, **({"owner_ref": {"note": "great transition", "url": "u"}} if owner else {})}
    ex = Exemplar(
        platform="tiktok", post_id=f"c{next(ids)}", url="https://www.tiktok.com/@girl/video/1", author="girl",
        files={"video": str(video)}, tech=tech,
        semantics={"creative": {"shots": shots, "format_hint": "beat_transition", "why_it_works": "contrast",
                                "safety": {}}},
    )  # fmt: skip
    s.add(ex)
    s.flush()
    return ex


def outbox(s: Session) -> list[TelegramOutbox]:
    return list(s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id)))


def open_slot(s: Session) -> PlanSlot:
    now = clock.now()
    acc = Account(character_id="mila", channel="tiktok", platform="tiktok", handle=f"h{next(ids)}", status="active",
                  timezone="America/New_York", posting_windows=[])  # fmt: skip
    s.add(acc)
    s.flush()
    slot = PlanSlot(character_id="mila", account_id=acc.id, date=now.date(), index=0,
                    target_at=now + timedelta(hours=5), deadline=now + timedelta(hours=4), format="video",
                    tier="free", status="open", window={})  # fmt: skip
    s.add(slot)
    s.flush()
    return slot


# ── An idea from one donor ────────────────────────────────────────────────────────────────────────────────────


def test_idea_from_one_donor_before_any_spending(
    s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = library(s, tmp_path)
    call, calls = gem(script_for(d))
    monkeypatch.setattr("core.gemini.json_call", call)
    ex = breakdown(s, tmp_path)
    idea = creative.propose(s, ex)
    c = idea.content
    assert idea.status == "proposed" and c["kind"] == "story"
    assert [x["donors"] for x in c["plan"]] == [[x.id] for x in shots_of(s, d)]  # the author's shots in order
    assert [x["seconds"] for x in c["plan"]] == [2.5, 2.5]
    assert [x["text"] for x in c["plan"]] == ["pov: he said 5 minutes", ""]  # one text per shot
    assert c["donor"]["exemplar_id"] == d.id and c["makeup"] == "light" and c["plan"][0]["outfit"].startswith("white")
    assert c["cost"] == engine.story_cost(c["plan"])
    assert c["critic"]["ok"] and c["critic"]["returned"] == []
    assert s.scalar(select(Job).where(Job.idea_id == idea.id)) is None  # no money spent
    video, card = outbox(s)[-2:]
    assert video.kind == "video" and video.media == [ex.files["video"]] and card.kind == "text"
    for part in (
        "the mirror check",
        f"Donor — one video: {d.url}",
        "Its shots in order — 2",
        "on-screen text: «pov: he said 5 minutes»",
        "makeup: light",
        "Hooks to choose from",
        "Critic: 8 of 8 — yes",
        "Sound: donor sound: original sound - her",
        "Price ≈ $",
    ):
        assert part in card.text, part
    assert "/10" not in card.text  # no interest score
    assert f"id {d.id} — 2 shot(s)" in calls[0] and "she turns to the mirror 0" in calls[0]  # the writer sees the donor
    assert "### instructions/video/animator.md" in calls[0] and "Wardrobe:" in calls[0]
    assert creative.pick(s, 5) == []  # this breakdown already has an idea


def test_scriptwriter_must_pick_a_listed_donor(
    s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = library(s, tmp_path)
    call, _ = gem(script_for(d, donor=999_999))
    monkeypatch.setattr("core.gemini.json_call", call)
    ex = breakdown(s, tmp_path)
    assert creative.propose(s, ex) is None and "did not pick a donor video" in ex.tech["remake_skip"]["why"]


def test_critic_says_no_one_return_then_refuse(
    s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = library(s, tmp_path)
    call, calls = gem([script_for(d), script_for(d, title="the mirror check v2")], [no("one_world", "two places"), YES])
    monkeypatch.setattr("core.gemini.json_call", call)
    idea = creative.propose(s, breakdown(s, tmp_path))
    assert idea.content["title"] == "the mirror check v2"  # the scriptwriter rewrote it, not the critic
    assert idea.content["critic"]["returned"] == ["one_world: two places"]
    assert "A critic checked your previous script" in calls[2] and "two places" in calls[2]
    assert "The critic returned the script once: one_world: two places" in outbox(s)[-1].text
    d2 = library(s, tmp_path)
    call, calls = gem(script_for(d2), [no("safe", "too revealing")])  # the critic says "no" twice
    monkeypatch.setattr("core.gemini.json_call", call)
    ex = breakdown(s, tmp_path)
    assert (
        creative.propose(s, ex) is None and "the critic says no: safe: too revealing" in ex.tech["remake_skip"]["why"]
    )
    assert len(calls) == 4  # script, critic, one return, critic


def test_repeat_is_not_proposed(s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    call, _ = gem(script_for(library(s, tmp_path)))
    monkeypatch.setattr("core.gemini.json_call", call)
    monkeypatch.setattr(creative, "repeat_of", lambda s, concept: 0.95)
    ex = breakdown(s, tmp_path)
    assert creative.propose(s, ex) is None and "repeats a recent idea" in ex.tech["remake_skip"]["why"]


# ── Donors: filters by fields, 30 days without a repeat ───────────────────────────────────────────────────────


def test_donor_hard_filter_and_30_days(s: Session, mila: Character, tmp_path: Path) -> None:
    good, five, old = library(s, tmp_path), library(s, tmp_path, plans=5), library(s, tmp_path)
    library(s, tmp_path, people=2)  # two people in the frame
    library(s, tmp_path, wan=False)  # not fit for Wan
    library(s, tmp_path, look={"gender": "male"})
    library(s, tmp_path, look={"age_group": "teen"})
    library(s, tmp_path, look={"skin_tone": "dark"})  # an incompatible look
    used = library(s, tmp_path)
    now = clock.now()
    donors.mark_used(s, [shots_of(s, used)[0].id], "mila", at=now - timedelta(days=3))
    donors.mark_used(s, [shots_of(s, old)[0].id], "mila", at=now - timedelta(days=31))
    got = {c["id"]: c for c in donors.candidates(s, "mirror", "mila", at=now)}
    assert set(got) == {good.id, five.id, old.id}
    assert len(got[five.id]["plans"]) == donors.MAX_PLANS and got[good.id]["seconds"] == 5.0
    assert got[good.id]["plans"][0]["action"] == "she turns to the mirror 0"
    assert used.id in {c["id"] for c in donors.candidates(s, "mirror", "mila", at=now, keep=used.id)}  # owner edit


def test_live_idea_holds_its_donor(
    s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = library(s, tmp_path)
    call, _ = gem(script_for(d))
    monkeypatch.setattr("core.gemini.json_call", call)
    assert creative.propose(s, breakdown(s, tmp_path)) is not None and d.id in donors.recently_used(s)
    ex = breakdown(s, tmp_path)
    assert creative.propose(s, ex) is None  # the only donor is held by a live idea — it is not in the list


def test_scriptwriter_sees_light_hair_outfit_and_phone(s: Session, mila: Character, tmp_path: Path) -> None:
    """A shot description has hairstyle, outfit, light source and phone; the scriptwriter sees them for every shot."""
    from brain import script
    from researcher import shots as rshots

    assert {"hairstyle", "outfit", "light_source", "phone"} <= set(rshots.schema()["required"])
    x = shots_of(s, library(s, tmp_path, plans=1))[0]
    x.semantics = {**x.semantics, "light_source": "window on the left", "hairstyle": "messy bun",
                   "outfit": "grey hoodie", "phone": "mirror_selfie"}  # fmt: skip
    s.flush()
    text = script.donors_text(donors.candidates(s, "mirror", "mila"))
    assert "light from: window on the left, hair: messy bun, wears: grey hoodie, filmed: mirror_selfie)" in text


def test_story_job_marks_uses(s: Session, mila: Character, tmp_path: Path) -> None:
    d = library(s, tmp_path, plans=3)
    plan = [{"n": i, "kind": "motion", "donors": [x.id], "seconds": 2.5, "text": ""}
            for i, x in enumerate(shots_of(s, d), 1)]  # fmt: skip
    meta = {**donors.donor_info(s, d.id), "title": "t", "makeup": "none"}
    engine.story_job(s, plan, meta, "mila")  # a test run is not a repeat in the feed
    assert not any(x.uses for x in shots_of(s, d))
    job = engine.story_job(s, plan, meta, "mila", "production", None)
    assert job.recipe_id == "story_one_donor" and job.params["steps"] == engine.STORY_STEPS
    assert job.params["min_shots"] == 2 and job.params["inputs"]["makeup"] == "none"
    assert job.params["story"]["url"] == d.url and job.params["inputs"]["shots"] == job.params["shots"]
    assert all(x.uses[0]["job_id"] == job.id for x in shots_of(s, d))
    assert d.id in donors.recently_used(s)
    assert d.id not in donors.recently_used(s, clock.now() + timedelta(days=31))


def test_failed_story_cancels_its_pieces(s: Session, mila: Character, tmp_path: Path) -> None:
    d = library(s, tmp_path)
    plan = [{"n": i, "donors": [x.id], "seconds": 2.5, "text": ""} for i, x in enumerate(shots_of(s, d), 1)]
    job = engine.story_job(s, plan, {"exemplar_id": d.id, "title": "t"}, "mila")
    status.move(s, job, "running", "producer")
    engine.fanout(s, job, engine.STORY_STEPS[0], 1)
    kids = list(s.scalars(select(Job).where(Job.parent_id == job.id)))
    assert len(kids) == 2 and not any(k.cancel_requested for k in kids)
    assert {k.params["inputs"]["video"] for k in kids} == {x.file for x in shots_of(s, d)}  # frames come from the donor
    engine._finish(s, job, "failed", "hangs for more than 3 h")
    assert all(k.cancel_requested for k in kids)


def test_makeup_of_the_script_goes_to_krea(s: Session, mila: Character, tmp_path: Path) -> None:
    """Makeup is a script field, not a face trait; its line goes into the Krea prompt addition of every shot."""
    from producer import prompter

    assert "eyeliner" not in " ".join(mila.card["look"]["features"])
    d = library(s, tmp_path)
    plan = [{"n": i, "donors": [x.id], "seconds": 2.5, "text": ""} for i, x in enumerate(shots_of(s, d), 1)]
    for level in ("none", "going_out"):
        job = engine.story_job(s, plan, {"exemplar_id": d.id, "makeup": level}, "mila")
        assert job.params["inputs"]["extra_prompt"].endswith(prompter.MAKEUP[level])
        status.move(s, job, "running", "producer")
        engine.fanout(s, job, engine.STORY_STEPS[0], 1)
        kids = list(s.scalars(select(Job).where(Job.parent_id == job.id)))
        assert all(k.params["inputs"]["extra_prompt"].endswith(prompter.MAKEUP[level]) for k in kids)
    job = engine.story_job(s, plan, {"exemplar_id": d.id}, "mila")
    assert job.params["inputs"]["extra_prompt"] == prompter.krea(mila.card["production"])  # no level — as in the frame


# ── 👍 → a job in a slot ──────────────────────────────────────────────────────────────────────────────────────


def test_approved_idea_becomes_one_donor_job_in_slot(
    s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = library(s, tmp_path)
    call, _ = gem(script_for(d))
    monkeypatch.setattr("core.gemini.json_call", call)
    idea = creative.propose(s, breakdown(s, tmp_path))
    slot = open_slot(s)
    status.move(s, idea, "approved", "owner")
    assert dispatcher.assign(s, clock.now()) >= 1
    job = s.scalar(select(Job).where(Job.idea_id == idea.id))
    assert job.recipe_id == "story_one_donor" and job.purpose == "production"
    assert job.params["slot_id"] == slot.id and job.params["exemplar_id"] == d.id
    assert job.params["story"]["url"] == d.url and job.params["story"]["title"] == "the mirror check"
    assert job.params["inputs"]["makeup"] == "light" and job.params["shots"][0]["outfit"].startswith("white ribbed")
    assert slot.status == "assigned" and slot.texts["caption"] == "always ready 🤍"
    assert all(x.uses and x.uses[0]["job_id"] == job.id for x in shots_of(s, d))


# ── Card, edits by words, sources ─────────────────────────────────────────────────────────────────────────────


def test_owner_reply_rewrites_idea_in_place(
    s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = library(s, tmp_path)
    call, _ = gem(script_for(d))
    monkeypatch.setattr("core.gemini.json_call", call)
    idea = creative.propose(s, breakdown(s, tmp_path))
    card = outbox(s)[-1]
    card.message_id = 901
    s.flush()
    call, calls = gem(script_for(d, title="no smile", makeup="none"))
    monkeypatch.setattr("core.gemini.json_call", call)
    s.add(TelegramInbox(update_id=next(ids), kind="message", module="brain", action="idea_edit",
                        payload="no makeup, morning", subject_type="idea", subject_id=str(idea.id)))  # fmt: skip
    s.flush()
    assert creative.edits(s) == 1
    assert "Owner's request: no makeup, morning" in calls[0] and f"id {d.id} —" in calls[0]  # the same donor is listed
    assert idea.content["title"] == "no smile" and idea.content["makeup"] == "none"
    assert idea.content["edits"][0]["text"] == "no makeup, morning"
    edit, reply = outbox(s)[-2:]
    assert edit.kind == "edit" and edit.edit_message_id == 901 and "Edits by your words" in edit.text
    assert "makeup: none" in edit.text and "rewritten by your edit" in reply.text


def test_panel_turns_reply_to_idea_card_into_edit(s: Session, mila: Character) -> None:
    from core import kv
    from core.telegram import panel

    kv.put(s, "telegram_owner", {"chat_id": 5})
    row = TelegramOutbox(module="brain", kind="text", text="idea", subject_type="idea", subject_id="77",
                         message_id=4242, status="sent")  # fmt: skip
    s.add(row)
    s.flush()
    upd = {"update_id": next(ids), "message": {"message_id": 1, "text": "no text on screen", "chat": {"id": 5},
                                                 "date": int(clock.now().timestamp()),
                                                 "reply_to_message": {"message_id": 4242}}}  # fmt: skip
    panel._message(s, None, upd, 5)  # type: ignore[arg-type]
    s.flush()
    item = s.scalars(select(TelegramInbox).order_by(TelegramInbox.id.desc())).first()
    assert (item.module, item.action, item.subject_id, item.payload) == (
        "brain",
        "idea_edit",
        "77",
        "no text on screen",
    )


def test_owner_links_first_and_one_shot_is_enough(s: Session, mila: Character, tmp_path: Path) -> None:
    spike = breakdown(s, tmp_path, x=30)
    mine = breakdown(s, tmp_path, owner=True, x=1)
    mine.semantics = {"creative": {**mine.semantics["creative"], "shots": mine.semantics["creative"]["shots"][:1]}}
    s.flush()
    assert creative.pick(s, 2) == [mine, spike]


def test_tick_respects_daily_limit(
    s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import kv

    call, _ = gem(script_for(library(s, tmp_path)))
    monkeypatch.setattr("core.gemini.json_call", call)
    monkeypatch.setitem(knowledge().settings.director.remake, "ideas", True)
    monkeypatch.setitem(knowledge().settings.director.remake, "ideas_per_day", 1)
    for _ in range(3):
        breakdown(s, tmp_path)
    kv.delete(s, "creative:last")
    assert creative.tick(s) == 1
    assert creative.tick(s) == 0  # earlier than every_minutes


def test_life_idea_rotates_series_and_borrows_mechanics(
    s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    call, calls = gem(script_for(library(s, tmp_path), series="studio days"))
    monkeypatch.setattr("core.gemini.json_call", call)
    breakdown(s, tmp_path, x=12)
    idea = creative.propose_life(s)
    assert idea.origin == "story" and idea.exemplar_id is None and idea.content["source"]["kind"] == "life"
    assert "series «studio days" in calls[0] and "## " not in calls[0][:10]
    assert idea.content["source"]["mechanisms"][0]["author"] == "girl"
    card = outbox(s)[-1].text
    assert "Source: the character's life" in card and "@girl" in card
    assert creative.next_series(s).startswith("market weekends")  # the next one is another series


def test_life_mechanic_rotates_formats(
    s: Session, mila: Character, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    call, _ = gem(script_for(library(s, tmp_path)))
    monkeypatch.setattr("core.gemini.json_call", call)
    a = breakdown(s, tmp_path, x=30)  # a beat transition — the strongest
    b = breakdown(s, tmp_path, x=5)
    b.semantics = {"creative": {**b.semantics["creative"], "format_hint": "grwm"}}
    s.flush()
    first = creative.propose_life(s)
    assert first.content["source"]["mechanisms"][0]["format"] == "beat_transition"
    second = creative.next_mechanism(s)
    assert second[0]["format"] == "grwm" and second[0]["url"] == b.url  # the transition was used — another format
    assert a.id != b.id


def test_few_formats_for_a_while(monkeypatch: pytest.MonkeyPatch) -> None:
    """director.remake.formats_only: until a date ideas come only from a few formats; after it — from all."""
    from brain.ideas import format_ok

    only = {"ids": ["single", "beat_transition", "grwm"], "until": "2026-12-18"}
    monkeypatch.setitem(knowledge().settings.director.remake, "formats_only", only)
    during, after = datetime(2026, 12, 10, tzinfo=UTC), datetime(2026, 12, 19, tzinfo=UTC)
    assert format_ok("single", during) and format_ok("beat_transition", during) and format_ok("grwm", during)
    assert not format_ok("pov_scene", during) and not format_ok("unknown", during)
    assert format_ok("pov_scene", after)


def test_first_posts_use_a_softer_dress_code(s: Session, mila: Character) -> None:
    """While an account has fewer than brain.first_posts.count posts — the softer dress code; then the channel's."""
    from brain import dress
    from core.models import Account, Publication

    acc = dress.main_account(s, "mila")
    if acc is None:
        acc = Account(character_id="mila", channel="tiktok", platform="tiktok", handle="dress_t",
                      timezone="America/New_York", status="active")  # fmt: skip
        s.add(acc)
        s.flush()
    assert dress.level(s, acc) == "casual" and "jeans" in dress.rule(s, "mila")
    assert "{dress_code}" in knowledge().prompt("remake_script")
    for _ in range(10):
        s.add(Publication(account_id=acc.id, character_id="mila", status="posted"))
    s.flush()
    assert dress.level(s, acc) == "fitted" and "going-out dresses" in dress.rule(s, "mila")


def test_before_after_concept_prefers_transition_donors(s: Session, mila: Character, tmp_path: Path) -> None:
    """A "before/after" concept on one donor needs a video where the look changes inside it; transition and GRWM
    videos get a boost and reach the scriptwriter's list."""
    plain = library(s, tmp_path)
    change = library(s, tmp_path, look={"categories": ["transition", "lifestyle"]})
    assert donors.change_wanted("she checks the mirror") == (set(), 0.0)
    assert [c["id"] for c in donors.candidates(s, "she checks the mirror", "mila", n=1)] == [plain.id]
    concept = "The finished look first, then rewind to the messy start: a state change on the beat"
    assert [c["id"] for c in donors.candidates(s, concept, "mila", n=1)] == [change.id]
