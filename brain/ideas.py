"""Story ideas — before any money is spent: the owner sees the idea first, then the machine pays for it.

Two sources:
- **a successful video of another creator** (a breakdown of a competitor spike or of a video the owner linked) — the
  original's mechanism played in the character's life;
- **the character's life** — a series from the card plus a proven mechanism of successful videos.

Path: donor candidates (brain/donors.py: 15–20 real videos from the library) → the scriptwriter picks one and fills
the script (brain/script.py) → the critic answers yes/no to 8 questions (brain/critic.py); not all "yes" — one
return to the scriptwriter with the reasons, still not all — no idea → repeat check → idea: the donor's shots in order
and a price → card to the owner (original video, donor frame, script). 👍 — the dispatcher puts the idea into a slot
and creates the job: a story from one donor (producer.engine.story_job). A text reply to the card — the scriptwriter
rewrites the idea. Source balance — director.remake.mix, at most ideas_per_day a day. Instructions —
knowledge/instructions/brain/ideas.md.
"""

from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from brain import critic, script
from core import clock, kv, status, vectors
from core.knowledge import knowledge
from core.models import Character, EmbText, Exemplar, Format, Idea, Shot, TelegramInbox, TelegramOutbox
from core.settings import settings
from core.telegram import cards
from core.telegram.outbox import send

MODULE = "brain"
KIND = "story"
RECIPE = "story_one_donor"


def _cfg() -> dict[str, Any]:
    return getattr(knowledge().settings.director, "remake", None) or {}


def character(s: Session) -> Character:
    """The character the machine works for (CHARACTER_ID in .env)."""
    ch = s.get(Character, settings().character_id)
    if ch is None:
        raise LookupError(f"character {settings().character_id} is not in the database — run `make init`")
    return ch


def format_ok(fmt: str | None, at: datetime | None = None) -> bool:
    """Optionally only a few formats for a while (director.remake.formats_only): an account that does 2–3 things is
    clearer to the algorithm and the viewer. After `until` — all formats. Owner links are never limited."""
    only = _cfg().get("formats_only") or {}
    if not only.get("ids") or (at or clock.now()).date().isoformat() > str(only.get("until") or "9999"):
        return True
    return fmt in only["ids"]


def fits(c: dict[str, Any]) -> bool:
    """A breakdown the character can play alone and without anything unsafe: at most one person in every shot, no
    words from director.remake.skip_words (weapons, fire, smoking …)."""
    words = _cfg().get("skip_words", [])
    text = " ".join(f"{x.get('what', '')} {x.get('text', '')}" for x in c.get("shots") or []).lower()
    if any((x.get("people") or 0) > 1 for x in c.get("shots") or []) or any(w in text for w in words):
        return False
    return "friend" not in text and "boyfriend" not in text


def _owner(ex: Exemplar) -> dict[str, Any] | None:
    t = ex.tech or {}
    return t.get("owner_ref") or t.get("owner_link")


def recent_stories(s: Session, n: int = 30) -> list[Idea]:
    rows = s.scalars(select(Idea).order_by(Idea.id.desc()).limit(n * 2))
    return [i for i in rows if (i.content or {}).get("kind") == KIND][:n]


def done(s: Session) -> set[int]:
    """Videos that already have a story idea."""
    q = select(Idea).where(Idea.content["kind"].astext == KIND, Idea.exemplar_id.is_not(None))
    return {i.exemplar_id for i in s.scalars(q)}


# ── Source 1: successful videos of other creators ───────────────────────────────────────────────────────────────


def pick(s: Session, n: int) -> list[Exemplar]:
    """Breakdowns for ideas: no minors and nothing explicit, the character plays alone (fits), no idea yet and not
    skipped. Order: owner links first, then the format not used for the longest time, then the spike strength — so
    the range does not narrow."""
    skip = done(s)
    used = Counter((i.content.get("source") or {}).get("format") for i in recent_stories(s, 10))
    found = []
    for e in s.scalars(select(Exemplar).where(Exemplar.semantics["creative"].isnot(None))):
        c = (e.semantics or {}).get("creative")
        if not isinstance(c, dict) or e.id in skip or "remake_skip" in (e.tech or {}):
            continue
        if any((c.get("safety") or {}).get(k) for k in ("minor", "explicit")) or not fits(c):
            continue
        if not [x for x in c.get("shots") or [] if x.get("people") == 1 and x.get("what") and x.get("place")]:
            continue
        if _owner(e) is None and not format_ok(c.get("format_hint")):
            continue
        x = float(((e.tech or {}).get("spike") or {}).get("x") or 0)
        found.append((_owner(e) is None, used[c.get("format_hint")], -x, e.id, e))
    return [e for *_, e in sorted(found, key=lambda t: t[:4])[:n]]


def propose(s: Session, ex: Exemplar, at: datetime | None = None) -> Idea | None:
    """Script from a breakdown on one donor → critic → idea. A refusal is marked on the video with the reason."""
    sc = script.write(s, ex) or {}
    checked = _check(s, sc)
    if isinstance(checked, str):
        ex.tech = {**(ex.tech or {}), "remake_skip": {"why": checked}}
        s.flush()
        return None
    c = (ex.semantics or {}).get("creative") or {}
    owner = _owner(ex)
    source = {
        "kind": "owner" if owner else "remake",
        "exemplar_id": ex.id,
        "url": ex.url,
        "author": ex.author,
        "x": ((ex.tech or {}).get("spike") or {}).get("x"),
        "format": c.get("format_hint"),
        "why": c.get("why_it_works"),
        "owner_note": (owner or {}).get("note"),
    }
    return make_idea(s, checked, source, at, ex)


# ── Source 2: the character's life ───────────────────────────────────────────────────────────────────────────


def next_series(s: Session) -> str:
    """The series that has not appeared among ideas for the longest time."""
    series = character(s).card.get("persona", {}).get("series") or []
    used = Counter(str((i.content or {}).get("series") or "").split(":")[0].strip().lower() for i in recent_stories(s))
    return min(series, key=lambda r: (used[r.split(":")[0].strip().lower()], series.index(r)))


def mechanisms(s: Session, n: int = 4) -> list[dict[str, Any]]:
    """Proven mechanisms: the strongest spikes of recent breakdowns, one per format — for variety."""
    rows = []
    for e in s.scalars(select(Exemplar).where(Exemplar.semantics["creative"].isnot(None))):
        c = (e.semantics or {}).get("creative")
        if not isinstance(c, dict) or any((c.get("safety") or {}).get(k) for k in ("minor", "explicit")):
            continue
        if not format_ok(c.get("format_hint")):
            continue
        x = float(((e.tech or {}).get("spike") or {}).get("x") or 0)
        hook = c.get("hook") or {}
        rows.append({
            "x": x, "format": c.get("format_hint"), "why": c.get("why_it_works"), "url": e.url, "author": e.author,
            "mechanism": f"{hook.get('mechanism', '')}: {c.get('structure_summary', '')}"[:400],
        })  # fmt: skip
    out, formats = [], set()
    for r in sorted(rows, key=lambda r: -r["x"]):
        if r["format"] not in formats:
            formats.add(r["format"])
            out.append(r)
        if len(out) >= n:
            break
    return out


def next_mechanism(s: Session) -> list[dict[str, Any]]:
    """One mechanism per life idea — the one whose format was used least in recent ideas (otherwise the scriptwriter
    keeps choosing the same before/after transition)."""
    bank = mechanisms(s, 8)
    if not bank:
        return []
    used = Counter((i.content.get("source") or {}).get("format") for i in recent_stories(s, 20))
    for i in recent_stories(s, 20):
        for m in (i.content.get("source") or {}).get("mechanisms") or []:
            used[m.get("format")] += 1
    return [min(bank, key=lambda m: (used[m["format"]], -m["x"]))]


def propose_life(s: Session, at: datetime | None = None) -> Idea | None:
    """An idea from the character's life: the next series + one rarely used proven mechanism → script on one donor →
    critic."""
    series, mech = next_series(s), next_mechanism(s)
    sc = script.write_life(s, series, mech) or {}
    checked = _check(s, sc)
    if isinstance(checked, str):
        kv.put(s, "creative:life_skip", {"series": series, "why": checked, "at": clock.now().isoformat()})
        return None
    keep = ("url", "author", "x", "format")
    source = {"kind": "life", "series": series, "mechanisms": [{k: m.get(k) for k in keep} for m in mech]}
    return make_idea(s, checked, source, at)


# ── Shared: check, idea, card ────────────────────────────────────────────────────────────────────────────────


def _check(s: Session, sc: dict[str, Any], returned: bool = False) -> dict[str, Any] | str:
    """The critic's yes/no (code decides) plus a repeat check. Not all "yes" — one return to the scriptwriter with the
    reasons. A string is a refusal reason."""
    if not sc.get("donor"):
        return "the scriptwriter did not pick a donor video from the list (or there are no fitting donors)"
    rev = critic.review(s, sc)
    if not rev["ok"] and not returned:
        again = script.fix(s, sc, rev["issues"]) or {}
        if again.get("donor"):
            return _check(s, {**again, "critic_first": rev["issues"]}, returned=True)
    if not rev["ok"]:
        return "the critic says no: " + "; ".join(rev["issues"])[:300]
    first = sc.get("critic_first") or []
    out = {**sc, "critic": {"ok": True, "answers": rev["answers"], "issues": rev["issues"], "returned": first}}
    if (sim := repeat_of(s, f"{out.get('title')}: {out.get('mechanism')}")) >= float(_cfg().get("novelty_max", 0.9)):
        return f"repeats a recent idea (similarity {sim:.2f})"
    return out


def repeat_of(s: Session, concept: str) -> float:
    """The highest similarity of an idea concept to ideas of the last weeks (BGE-M3 vectors)."""
    import numpy as np

    ids = [str(i.id) for i in recent_stories(s, 40)]
    if not ids:
        return 0.0
    rows = s.scalars(
        select(EmbText.vector).where(
            EmbText.subject_type == "idea", EmbText.kind == "concept", EmbText.subject_id.in_(ids)
        )
    ).all()
    if not rows:
        return 0.0
    q = np.array(vectors.embed_texts([concept])[0], dtype=np.float32)
    return float(max(np.array(list(v), dtype=np.float32) @ q for v in rows))


def outfit_of(s: Session, sc: dict[str, Any]) -> str:
    """The outfit of the shots: from the script; if the script kept the donor's clothes and they are bolder than the
    channel's dress code allows — an everyday outfit."""
    if sc.get("outfit"):
        return str(sc["outfit"])
    from brain import dress

    level = dress.level(s, dress.main_account(s, character(s).id))
    bold = [p for p in sc.get("donor_plans") or [] if p.get("outfit_level")]
    if any(not knowledge().taxonomy.allowed(p["outfit_level"], level) for p in bold):
        return "an everyday casual outfit"
    return ""


def content_of(s: Session, sc: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    """Idea content: script fields, the donor's shots in order (shot, seconds, text), the donor with its sound, the
    price."""
    from brain import donors
    from producer import engine

    outfit = outfit_of(s, sc)
    plan = [
        {
            "n": i, "kind": "motion", "donors": [p["shot"]], "seconds": p["seconds"], "text": sc["texts"][i - 1],
            "action": p.get("action") or "", "place": p.get("place") or "", "framing": p.get("framing") or "",
            **({"outfit": outfit} if outfit else {}),
        }
        for i, p in enumerate(sc["donor_plans"], 1)
    ]  # fmt: skip
    donor = donors.donor_info(s, int(sc["donor"]))
    sound = donor.get("sound") or {}
    return {
        "kind": KIND,
        "title": sc.get("title"),
        "concept": f"{sc.get('title')}: {sc.get('mechanism')}",
        "mechanism": sc.get("mechanism"),
        "why": sc.get("why"),
        "series": sc.get("series") or source.get("series") or "",
        "world": sc.get("world") or "",
        "outfit": outfit,
        "makeup": sc.get("makeup") or "light",
        "light": sc.get("light") or "",
        "hooks": sc.get("hooks") or [],
        "caption": sc.get("caption"),
        "hashtags": sc.get("hashtags") or [],
        "sound_note": f"donor sound: {sound.get('track') or sound.get('song') or 'original'}" if sound else "",
        "text_on_screen": plan[0]["text"] if plan else "",
        "plan": plan,
        "donor": donor,
        "cost": engine.story_cost(plan),
        "critic": sc.get("critic") or {},
        "source": source,
    }


def make_idea(
    s: Session, sc: dict[str, Any], source: dict[str, Any], at: datetime | None = None, ex: Exemplar | None = None
) -> Idea:
    at = at or clock.now()
    k = knowledge()
    content = content_of(s, sc, source)
    ch = character(s)
    fmt = source.get("format") if source.get("format") and s.get(Format, source["format"]) else None
    origin = {"owner": "owner", "life": "story"}.get(source.get("kind"), "creative")
    idea = Idea(
        character_id=ch.id,
        platform="tiktok",
        origin=origin,
        exemplar_id=ex.id if ex else None,
        format_id=fmt,
        recipe_id=RECIPE,
        recipe_version=k.version("prompts/remake_script.md"),
        card_version=ch.version,
        content=content,
        score_snapshot={"x": source.get("x")},
        llm={"model": k.settings.brain["ideas"]["model"], "usd": sc.get("usd"), "prompt": "remake_script+critic"},
        expires_at=at + timedelta(days=int(_cfg().get("idea_days", 3))),
        status="draft",
    )
    status.created(s, idea, MODULE, f"story idea: {source.get('kind')}")
    vectors.save(
        s, EmbText, ("idea", idea.id), "concept", vectors.text_model(), vectors.embed_texts([content["concept"]])[0]
    )
    status.move(s, idea, "proposed", MODULE)
    if k.settings.brain["ideas"].get("auto_approve"):
        status.move(s, idea, "approved", MODULE, "auto approve — no owner 👍")
    else:
        send_card(s, idea, ex)
    return idea


def card_text(idea: Idea) -> str:
    """The idea card: source, mechanism, the donor's shots with on-screen texts, look, hooks, critic, caption, price."""
    c = idea.content
    cost, donor = c["cost"], c.get("donor") or {}
    lines = [f"💡 Idea {idea.id} · «{c.get('title')}»", ""]
    lines += _source_lines(c)
    lines += ["", f"Mechanism: {c.get('mechanism')}"]
    if c.get("why"):
        lines.append(f"Why people watch to the end: {c['why']}")
    total = sum(float(x["seconds"]) for x in c["plan"])
    lines += [
        "",
        f"Donor — one video: {donor.get('url')} — @{donor.get('author')}",
        f"Its shots in order — {len(c['plan'])}, ≈ {total:.0f} s (room, light and motion come from it, cuts like the "
        "author's):",
    ]
    for x in c["plan"]:
        lines.append(f"{x['n']}. {x['seconds']:g} s — {str(x.get('action') or '')[:200]}")
        if x.get("text"):
            lines.append(f"   on-screen text: «{x['text']}»")
    look = [f"outfit: {c['outfit']}" if c.get("outfit") else "outfit: as in the donor"]
    look.append(f"makeup: {c.get('makeup')}")
    if c.get("light"):
        look.append(f"light: {c['light']}")
    lines += ["", "; ".join(look)]
    if c.get("hooks"):
        lines.append("Hooks to choose from (the first one is in the video):")
        lines += [f"   {i}. «{h}»" for i, h in enumerate(c["hooks"], 1)]
    crit = c.get("critic") or {}
    if crit.get("returned"):
        lines += ["", "The critic returned the script once: " + "; ".join(crit["returned"])[:400]]
    elif crit.get("issues"):
        lines += ["", "Critic: " + "; ".join(crit["issues"])[:300]]
    else:
        lines += ["", "Critic: 8 of 8 — yes"]
    if c.get("edits"):
        lines.append("Edits by your words: " + "; ".join(e["text"] for e in c["edits"])[:300])
    tags = " ".join(f"#{h.lstrip('#')}" for h in c.get("hashtags") or [])
    lines += ["", f"Caption: {c.get('caption') or ''} {tags}".rstrip()]
    if c.get("sound_note"):
        lines.append(f"Sound: {c['sound_note']} — the link goes to the package")
    lines += [
        "",
        f"Price ≈ ${cost['total']:.2f}: Wan ${cost['wan']:.2f}, frames ${cost['photos']:.2f}",
        "",
        "👍 — make it. 👎 — reason. Reply to this card with text — the idea will be rewritten.",
    ]
    return "\n".join(lines)


def _source_lines(c: dict[str, Any]) -> list[str]:
    src, lines = c["source"], []
    if src.get("kind") == "life":
        lines.append(f"Source: the character's life, series «{str(c.get('series'))[:120]}»")
        refs = ", ".join(f"@{m.get('author')} (×{float(m.get('x') or 0):.0f})" for m in src.get("mechanisms") or [])
        if refs:
            lines.append(f"Mechanisms borrowed from: {refs}")
        return lines
    origin = "your link" if src.get("kind") == "owner" else (
        f"×{src['x']:g} of the author's usual views" if src.get("x") else "")  # fmt: skip
    lines.append(f"Original: {src.get('url')} — @{src.get('author')}" + (f", {origin}" if origin else ""))
    if src.get("owner_note"):
        lines.append(f"Your note: {src['owner_note']}")
    if src.get("why"):
        lines.append(f"Why the original worked: {str(src['why'])[:400]}")
    return lines


def _card_row(s: Session, idea: Idea) -> TelegramOutbox | None:
    return s.scalars(
        select(TelegramOutbox)
        .where(TelegramOutbox.subject_type == "idea", TelegramOutbox.subject_id == str(idea.id),
               TelegramOutbox.message_id.is_not(None), TelegramOutbox.kind != "edit")
        .order_by(TelegramOutbox.id.desc())
    ).first()  # fmt: skip


def donor_frame(s: Session, idea: Idea) -> str | None:
    """A still of the first donor shot (saved by Researcher next to the shot file)."""
    plan = (idea.content or {}).get("plan") or []
    shot = s.get(Shot, plan[0]["donors"][0]) if plan and plan[0].get("donors") else None
    jpg = Path(shot.file).with_suffix(".jpg") if shot and shot.file else None
    return str(jpg) if jpg and jpg.exists() else None


def send_card(s: Session, idea: Idea, ex: Exemplar | None) -> None:
    """Three messages: the original video, the donor frame, the idea card with buttons (a Telegram media caption holds
    only 1024 characters, so the card goes as text)."""
    donor = (idea.content or {}).get("donor") or {}
    src = ex or (s.get(Exemplar, donor["exemplar_id"]) if donor.get("exemplar_id") else None)
    video = ((src.files or {}).get("video")) if src else None
    if video and Path(video).exists():
        send(s, MODULE, f"🎬 Original for idea {idea.id}", kind="video", media=[video])
    if frame := donor_frame(s, idea):
        send(s, MODULE, f"🖼 Donor frame for idea {idea.id} (shot 1)", kind="photo", media=[frame])
    cards.card(s, MODULE, ("idea", idea.id), "idea", card_text(idea), extra=[("⏳ Later", "later")])


# ── Owner decisions and edits ────────────────────────────────────────────────────────────────────────────────


def handle(s: Session, d: Any) -> None:
    """The owner's decision on an idea card."""
    idea = s.get(Idea, int(d.subject_id))
    if idea is None or idea.status not in ("proposed", "approved"):
        return
    if d.verdict == "approve" and idea.status == "proposed":
        status.move(s, idea, "approved", "owner")
    elif d.verdict == "reject":
        status.move(s, idea, "rejected" if idea.status == "proposed" else "cancelled", "owner", ", ".join(d.reasons))
    elif d.verdict == "later":
        idea.llm = {**(idea.llm or {}), "later": clock.now().isoformat()}


def edits(s: Session) -> int:
    """Text replies of the owner to idea cards: the scriptwriter rewrites the idea, the critic checks it, the card is
    rewritten in place. An idea already in work is not changed — the owner gets an answer."""
    rows = s.scalars(
        select(TelegramInbox).where(
            TelegramInbox.module == MODULE, TelegramInbox.action == "idea_edit", TelegramInbox.handled.is_(False)
        )
    ).all()
    for item in rows:
        item.handled = True
        s.commit()  # a retry after a crash does not pay for a second call
        idea = s.get(Idea, int(item.subject_id))
        if idea is None or (idea.content or {}).get("kind") != KIND or idea.status != "proposed":
            state = idea.status if idea else "missing"
            send(s, MODULE, f"Idea {item.subject_id}: edit not applied — the idea no longer waits for an answer "
                            f"({state}).")  # fmt: skip
            continue
        item.result = revise_idea(s, idea, item.payload or "")
        send(s, MODULE, item.result)
        s.commit()
    return len(rows)


def revise_idea(s: Session, idea: Idea, request: str) -> str:
    c = idea.content
    current = {k: c.get(k) for k in ("title", "mechanism", "why", "world", "outfit", "makeup", "light", "hooks",
                                     "caption", "hashtags", "series")}  # fmt: skip
    current.update(donor=(c.get("donor") or {}).get("exemplar_id"), texts=[x.get("text", "") for x in c["plan"]])
    sc = script.revise(s, current, request) or {}
    if not sc.get("donor"):
        return f"Idea {idea.id}: the scriptwriter could not apply the edit — try saying it differently."
    checked = _check(s, sc, returned=True)  # an owner edit gets no second round
    if isinstance(checked, str):
        return f"Idea {idea.id}: after the edit — {checked}"
    new = content_of(s, checked, c["source"])
    new["edits"] = [*(c.get("edits") or []), {"text": request[:200], "at": clock.now().isoformat()}]
    idea.content = new
    s.flush()
    if row := _card_row(s, idea):
        send(s, MODULE, card_text(idea), kind="edit", buttons=row.buttons, edit_message_id=row.message_id,
             subject=("idea", idea.id))  # fmt: skip
    return f"Idea {idea.id} rewritten by your edit — the card is updated."


def expire(s: Session, at: datetime | None = None) -> int:
    """An idea without an answer expires after its deadline. The deadline moves by the brain's downtime: the owner did
    not see new cards while the machine was off."""
    from core import worktime

    at = at or clock.now()
    rows = [
        i
        for i in s.scalars(select(Idea).where(Idea.status == "proposed", Idea.expires_at < at))
        if i.expires_at + timedelta(seconds=worktime.idle_seconds(s, MODULE, i.created_at, at)) < at
    ]
    for i in rows:
        status.move(s, i, "expired", MODULE, "no answer before the deadline")
    return len(rows)


def auto_pending(s: Session) -> int:
    """Auto-approve mode (brain.ideas.auto_approve): ideas whose cards were sent earlier also go to work."""
    if not knowledge().settings.brain["ideas"].get("auto_approve"):
        return 0
    rows = s.scalars(select(Idea).where(Idea.status == "proposed")).all()
    for idea in rows:
        status.move(s, idea, "approved", MODULE, "auto approve — no owner 👍")
    return len(rows)


def cancel(s: Session, idea_ids: list[int], why: str, actor: str = "owner") -> list[str]:
    """Cancel ideas by the owner's word. The idea's job, if any, is cancelled on a step boundary."""
    from core.models import Job

    out = []
    for iid in idea_ids:
        idea = s.get(Idea, iid)
        if idea is None or idea.status not in ("proposed", "approved"):
            out.append(f"idea {iid}: not active — skipped")
            continue
        status.move(s, idea, "cancelled", actor, why)
        for j in s.scalars(
            select(Job).where(Job.idea_id == iid, Job.status.in_(("queued", "running", "waiting_owner")))
        ):
            j.cancel_requested = True
        out.append(f"idea {iid}: cancelled")
    s.flush()
    return out


# ── Tick: source balance ─────────────────────────────────────────────────────────────────────────────────────


def tick(s: Session, at: datetime | None = None) -> int:
    """Every every_minutes — one new idea from the source that is most behind today (director.remake.mix); at most
    ideas_per_day a day."""
    cfg = _cfg()
    if not cfg.get("ideas"):
        return 0
    at = at or clock.now()
    last = kv.get(s, "creative:last")
    if last and at - datetime.fromisoformat(last["at"]) < timedelta(minutes=int(cfg.get("every_minutes", 30))):
        return 0
    kv.put(s, "creative:last", {"at": at.isoformat()})
    day = clock.local(at).replace(hour=0, minute=0, second=0, microsecond=0)
    today = [i for i in s.scalars(select(Idea).where(Idea.created_at >= day)) if (i.content or {}).get("kind") == KIND]
    if len(today) >= int(cfg.get("ideas_per_day", 6)):
        return 0
    mix = cfg.get("mix") or {"remake": 4, "life": 2}
    have = Counter("life" if (i.content.get("source") or {}).get("kind") == "life" else "remake" for i in today)
    order = sorted(mix, key=lambda k: have[k] / max(float(mix[k]), 0.1))
    for kind in order:
        if kind == "life":
            if propose_life(s, at):
                s.commit()
                return 1
            continue
        for ex in pick(s, 3):  # the scriptwriter and the critic filter — take candidates with a margin
            idea = propose(s, ex, at)
            s.commit()
            if idea:
                return 1
    return 0
