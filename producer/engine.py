"""Producer job engine: runs the steps of a recipe one by one — generator, tool, gate.

queued ──► running ⇄ waiting_owner ──► done | failed | cancelled

- Generator step: mark "submitting" → send the task to the provider → store the task id → poll on later ticks. A paid
  step passes the fuses first (module pause, abnormal spend, provider balance, spend cap). A restart waits for the
  same task instead of paying twice.
- Gate: the result goes to the owner as a Telegram card and the job waits. 👍 — go on; 👎 — the recipe rule decides:
  redo a step or fail.
- A gate with no answer for `producer.gate_timeout_days` of working time cancels the job; a task running longer than
  the fuse limit is stopped (core/fuses.py). Downtime of the machine does not count (core/worktime.py).
- "Retry later" errors (network, gateway, provider failure without a charge) make the step wait and retry by itself,
  up to `producer.retry_later.max` times; "broken" errors (bad data) fail the step.
- A cancel request is applied only on a step boundary: a task that is already paid for is finished.

One tick does at most one action per job, so a long step never blocks the others.

Assembly job (the story): a `fanout` step creates one child job per shot of a phase (frame or video), `join` waits
until they finish. The child key is "shot:phase:attempt", so a restart never creates a second child. The `frames`
gate is an album of numbered frames: 👎 with numbers redoes only those shots (frame reason — new seed, source
reason — next donor shot), the other frames stay.
"""

from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import clock, costs, events, fuses, status
from core.db import session
from core.knowledge import knowledge
from core.models import Asset, Decision, Job, JobStep, TelegramInbox
from core.telegram import cards
from producer import generators
from producer.adapters.base import AdapterError, RetryLater, transient

MODULE = "producer"
ACTIVE = ("queued", "running", "waiting_owner")


def steps_of(job: Job) -> list[dict[str, Any]]:
    """Steps of a job. The recipe is pinned to the job on its first tick: editing a recipe does not change started
    jobs."""
    if job.params.get("steps"):
        return job.params["steps"]
    steps = [st.model_dump(exclude_none=True) for st in knowledge().recipes[job.recipe_id].steps]
    job.params = {**job.params, "steps": steps}
    return steps


def _rows(s: Session, job: Job) -> list[JobStep]:
    return list(s.scalars(select(JobStep).where(JobStep.job_id == job.id).order_by(JobStep.n)))


def _next_n(s: Session, job: Job) -> int:
    return (s.scalar(select(func.max(JobStep.n)).where(JobStep.job_id == job.id)) or 0) + 1


def _finish(s: Session, job: Job, state: str, why: str | None = None) -> str:
    job.error = why or job.error
    status.move(s, job, state, MODULE, why)
    if state in ("failed", "cancelled"):  # shots of a failed assembly must not keep spending money
        for c in s.scalars(select(Job).where(Job.parent_id == job.id, Job.status.in_(ACTIVE))):
            c.cancel_requested = True
    return f"job:{state}"


def retry(s: Session, job_id: int, actor: str = "owner") -> str:
    """Retry a failed job from the failed step: finished steps and gate decisions stay, the step runs again."""
    job = s.get(Job, job_id, with_for_update=True)
    if job is None or job.status != "failed":
        return f"job {job_id}: only a failed job can be retried (now {job.status if job else 'missing'})"
    if job.idea_id and (
        other := s.scalar(
            select(Job.id)
            .where(Job.idea_id == job.idea_id, Job.id != job.id, Job.status.in_((*ACTIVE, "done")))
            .limit(1)
        )
    ):  # one live story per idea — never pay twice for the same idea
        return f"job {job_id}: idea {job.idea_id} already has job {other} — not starting a second one"
    last = s.scalars(
        select(JobStep).where(JobStep.job_id == job.id, JobStep.status == "failed").order_by(JobStep.n.desc())
    ).first()
    if last is None:  # an engine crash left a step "pending" and never sent — retry that one
        last = s.scalars(
            select(JobStep)
            .where(JobStep.job_id == job.id, JobStep.status == "pending", JobStep.external_task_id.is_(None))
            .order_by(JobStep.n.desc())
        ).first()
        if last is not None:
            last.outputs = {k: v for k, v in (last.outputs or {}).items() if k != "submitting_at"}
            status.move(s, last, "failed", actor, "engine crash before submit — retry")
    if last is None:
        return f"job {job_id}: no failed step"
    job.params = {**(job.params or {}), "retried_steps": [*(job.params or {}).get("retried_steps", []), last.n]}
    job.error = None
    status.move(s, job, "queued", actor, f"retry from step {last.step}")
    return f"job {job_id}: retry from step {last.step} (was: {last.error})"


# ── Tick ─────────────────────────────────────────────────────────────────────────────────────────────────────


def tick(at: datetime | None = None, limit: int = 60) -> Counter:
    at = at or clock.now()
    out: Counter = Counter()
    with session() as s:
        out["decisions"] = handle_decisions(s)
        out["timeouts"] = gate_timeouts(s, at)
        ids = list(  # production jobs before test jobs
            s.scalars(
                select(Job.id)
                .where(Job.status.in_(ACTIVE))
                .order_by((Job.purpose == "production").desc(), Job.id)
                .limit(limit)
            )
        )
    for jid in ids:
        if got := _advance_one(jid, at):
            out[got] += 1
    with session() as s:  # stuck tasks are checked after polling, so a finished result is picked up first
        out["stuck"] = fuses.fail_stuck(s, MODULE, at)
    return out


def _advance_one(jid: int, at: datetime) -> str | None:
    """One action of one job in its own transaction. None — the job is no longer active."""
    with session() as s:
        job = s.get(Job, jid, with_for_update=True)
        if job is None or job.status not in ACTIVE:
            return None
        try:
            got = advance(s, job, at)
            if (job.params or {}).get("engine_errors"):  # the tick passed — reset the transient error counter
                job.params = {k: v for k, v in job.params.items() if k != "engine_errors"}
            return got
        except Exception as e:  # noqa: BLE001 — one broken job must not stop the others
            s.rollback()
            job = s.get(Job, jid, with_for_update=True)
            n = int((job.params or {}).get("engine_errors", 0)) + 1
            if _engine_transient(e) and n <= _retry_cfg()[0]:  # network blinked, database busy — next tick
                job.params = {**(job.params or {}), "engine_errors": n}
                events.log(s, MODULE, "warning", "engine", f"job {jid}: transient error {n}: {str(e)[:200]}",
                           {"job_id": jid})  # fmt: skip
                return "later"
            _finish(s, job, "failed", f"engine error: {str(e)[:300]}")
            events.log(s, MODULE, "error", "engine", f"job {jid}: {str(e)[:200]}", {"job_id": jid})
            return "error"


def _engine_transient(e: BaseException) -> bool:
    """A tick error that will pass by itself: network, gateway, busy database. A bug in code or data will not."""
    from sqlalchemy.exc import OperationalError

    return isinstance(e, OperationalError) or transient(e)


def _retry_cfg() -> tuple[int, list[float]]:
    """producer.retry_later: how many times to retry a "retry later" error and after how many minutes."""
    cfg = knowledge().settings.producer.get("retry_later") or {}
    return int(cfg.get("max", 3)), [float(x) for x in cfg.get("minutes", [5, 15, 45])] or [5.0]


def _later(s: Session, step: JobStep, why: str) -> bool:
    """Postpone a step: the next submit happens after the pause from producer.retry_later. False — no retries left."""
    most, waits = _retry_cfg()
    n = int((step.outputs.get("retry_later") or {}).get("n", 0))
    if n >= most:
        return False
    after = clock.now() + timedelta(minutes=waits[min(n, len(waits) - 1)])
    step.outputs = {**step.outputs, "retry_later": {"n": n + 1, "after": after.isoformat(), "why": why[:300]}}
    step.error = f"retry {n + 1}/{most} after {after:%H:%M}: {why[:300]}"
    events.log(s, MODULE, "warning", "retry_later", f"job {step.job_id}, step {step.step}: {step.error}",
               {"job_id": step.job_id, "step_id": step.id})  # fmt: skip
    return True


def advance(s: Session, job: Job, at: datetime) -> str:
    """One action of a job: start, poll, open a gate, apply a decision or finish."""
    if job.status == "queued":
        if job.cancel_requested:
            return _finish(s, job, "cancelled", "cancelled before start")
        status.move(s, job, "running", MODULE)
    rows = _rows(s, job)
    floor = 0  # rows of a step count only if they are newer than the rows of earlier steps (step redo)
    for spec in steps_of(job):
        mine = [r for r in rows if r.step == spec["id"] and r.n > floor]
        last = mine[-1] if mine else None
        if last is None:
            if job.cancel_requested:
                return _finish(s, job, "cancelled", "cancelled on a step boundary")
            return start(s, job, spec, rows)
        if last.status in ("done", "approved"):
            floor = last.n
            job.current_step = spec["id"]
            continue
        if last.status == "running" and spec.get("join"):
            return poll_join(s, job, spec, last)
        if last.status == "running":
            return poll(s, job, last)
        if last.status == "pending":
            if job.cancel_requested and not last.outputs.get("submitting_at"):  # not sent — not paid
                status.move(s, last, "cancelled", MODULE, "job cancelled before submit")
                return _finish(s, job, "cancelled", f"cancelled before submitting step {spec['id']}")
            return submit(s, job, last)
        if last.status == "waiting":
            if job.status != "waiting_owner":
                status.move(s, job, "waiting_owner", MODULE, f"gate {spec['id']}")
            return "waiting"
        if last.status == "rejected":
            return on_reject(s, job, spec, last, rows)
        if last.status == "failed":
            if last.n in (job.params or {}).get("retried_steps", []):
                return start(s, job, spec, rows)  # the owner asked to retry this step
            if spec.get("optional"):
                floor = last.n
                continue
            return _finish(s, job, "failed", f"step {spec['id']}: {last.error}")
        if last.status == "cancelled":
            return _finish(s, job, "cancelled", f"step {spec['id']} cancelled")
    return _finish(s, job, "done")


# ── Steps ────────────────────────────────────────────────────────────────────────────────────────────────────


ALIASES = {"from": "frame", "motion": "video"}  # recipe parameter names → adapter inputs


def _media(rows: list[JobStep]) -> dict[str, str]:
    """The first file of every finished step: inputs of the next steps are built from them."""
    return {r.step: r.outputs["files"][0] for r in rows if r.status in ("done", "approved") and r.outputs.get("files")}


def resolve(job: Job, spec: dict[str, Any], rows: list[JobStep]) -> dict[str, Any]:
    """Step inputs: the job inputs plus outputs of earlier steps named by the recipe (from: prep, frame: frame,
    motion: exemplar.video, lora: character.active_lora). A tool without an explicit input takes the last result."""
    base = dict(job.params.get("inputs", {}))
    done = _media(rows)
    out = dict(base)
    for k, v in (spec.get("params") or {}).items():
        key = ALIASES.get(k, k)
        if isinstance(v, str) and v in done:
            out[key] = done[v]
        elif v == "exemplar.video":
            out[key] = base.get("video")
        elif v == "exemplar.best_face_frame":
            out[key] = done.get("best_frame")
        elif v == "character.active_lora":
            out[key] = base.get("lora")
        elif isinstance(v, str) and v.startswith("input."):
            out[key] = base.get(v.removeprefix("input."))
        elif isinstance(v, str) and v.endswith(".by_n"):  # shot files by number — from a join step
            row = next((r for r in reversed(rows) if r.step == v[:-5] and r.status == "done"), None)
            out[key] = (row.outputs.get("by_n") or {}) if row else {}
        else:
            out[key] = v
    last = next((r.outputs["files"][0] for r in reversed(rows) if r.status == "done" and r.outputs.get("files")), None)
    if spec.get("tool") and "media" not in out and last:
        out["media"] = last
    return out


def start(s: Session, job: Job, spec: dict[str, Any], rows: list[JobStep]) -> str:
    n = _next_n(s, job)
    if spec.get("capability"):
        source = (job.params.get("generators") or {}).get(spec["capability"]) or generators.default_source(
            spec["capability"]
        )
        c, version = generators.card(source)
        inputs = resolve(job, spec, rows)
        tries = sum(1 for r in rows if r.step == spec["id"])
        if tries and "seed" in inputs:
            inputs["seed"] = int(inputs["seed"]) + tries  # a redo after 👎 gets another seed
        step = JobStep(job_id=job.id, n=n, step=spec["id"], kind="generator", tool=c["id"], tool_version=version,
                       inputs={**inputs, "source": source}, status="pending")  # fmt: skip
        status.created(s, step, MODULE)
        return submit(s, job, step)
    if spec.get("gate"):
        return open_gate(s, job, spec, rows, n)
    if spec.get("fanout"):
        return fanout(s, job, spec, n)
    if spec.get("join"):
        return open_join(s, job, spec, n)
    return run_tool(s, job, spec, rows, n)


def run_tool(s: Session, job: Job, spec: dict[str, Any], rows: list[JobStep], n: int) -> str:
    """A tool is a local code step (ffmpeg, OpenCV): runs at once and costs nothing."""
    from producer.tools import runner

    tool = spec["tool"]
    t = knowledge().tools[tool]
    step = JobStep(job_id=job.id, n=n, step=spec["id"], kind="tool", tool=tool,
                   tool_version=knowledge().version(f"tools/{tool}.yaml"), inputs=resolve(job, spec, rows),
                   status="pending")  # fmt: skip
    status.created(s, step, MODULE)
    status.move(s, step, "running", MODULE)
    try:
        res = runner.run(
            tool, step.inputs, generators.out_dir(job.character_id, job.id, n), t.model_extra.get("params", {})
        )
    except (AdapterError, ValueError, OSError) as e:
        step.error = str(e)[:500]
        status.move(s, step, "failed", MODULE, step.error)
        return "tool:failed"
    _store(s, job, step, res)
    status.move(s, step, "done", MODULE)
    return "tool:done"


def _store(s: Session, job: Job, step: JobStep, res: Any) -> None:
    """Step files become assets with lineage; measured properties go to the step outputs."""
    kind = "video" if res.files and res.files[0].suffix.lower() in (".mp4", ".webm", ".mov") else "image"
    parents = [int(a) for a in step.inputs.get("parents", [])]
    made = []
    for f in res.files:
        a = Asset(character_id=job.character_id, kind=kind, path=str(f), job_id=job.id, step_id=step.id,
                  parents=parents)  # fmt: skip
        made.append(status.created(s, a, MODULE).id)
    step.outputs = {**step.outputs, "assets": made, "files": [str(f) for f in res.files], "kind": kind, **res.meta}
    step.time_s = res.seconds


def submit(s: Session, job: Job, step: JobStep) -> str:
    wait = (step.outputs.get("retry_later") or {}).get("after")
    if wait and clock.now() < datetime.fromisoformat(wait):
        return "step:later"  # transient error — wait for the pause before retrying
    c, _ = generators.card(step.inputs["source"])
    if step.outputs.get("submitting_at") and not step.external_task_id:
        step.error = "submit was interrupted before the task id was saved — check the provider dashboard"
        status.move(s, step, "failed", MODULE, step.error)
        events.log(s, MODULE, "error", "paid", f"job {job.id}: {step.error}", {"step_id": step.id})
        return "step:interrupted"
    if generators.paid(c):
        if not fuses.can_spend(s, MODULE):
            return "step:fuse"
        if over_cap(s, generators.service(c)):
            return "step:cap"
        need = float(c.get("params", {}).get("min_balance_usd", 0))
        if need and (left := generators.balance(c)) is not None:
            if not fuses.balance_ok(s, MODULE, generators.service(c), left, need):
                return "step:balance"
    step.outputs = {**step.outputs, "submitting_at": clock.now().isoformat()}
    step.attempts += 1
    s.commit()
    inputs = {k: v for k, v in step.inputs.items() if k != "source"}
    try:
        task = generators.adapter(c).submit_task(c, inputs)
    except Exception as e:  # noqa: BLE001 — a submit error is either "retry later" or "broken"
        import httpx

        paid = generators.paid(c)
        step.outputs = {k: v for k, v in step.outputs.items() if k != "submitting_at"}
        if transient(e, paid_submit=paid) and _later(s, step, str(e)):
            return "step:later"  # no task was created — retry later
        if paid and isinstance(e, httpx.HTTPError) and not transient(e, paid_submit=True):
            step.error = f"unclear whether the task was created ({str(e)[:300]}) — check {generators.service(c)}"
        elif isinstance(e, AdapterError | OSError | RuntimeError | httpx.HTTPError):  # not created — not paid
            step.error = f"not submitted: {str(e)[:400]}"
        else:
            raise  # a bug — engine error
        status.move(s, step, "failed", MODULE, step.error)
        return "step:failed"
    step.external_task_id = task
    step.outputs = {k: v for k, v in step.outputs.items() if k != "submitting_at"}
    step.error = None
    status.move(s, step, "running", MODULE, f"task {task}")
    s.commit()
    return "step:submitted"


def poll(s: Session, job: Job, step: JobStep) -> str:
    c, _ = generators.card(step.inputs["source"])
    ad = generators.adapter(c)
    folder = generators.out_dir(job.character_id, job.id, step.n)
    try:
        res = ad.poll_task(c, step.external_task_id, folder)
    except RetryLater as e:  # the task died at the provider without a charge — submit again later
        if _later(s, step, str(e)):
            lost = [*step.outputs.get("tasks_lost", []), step.external_task_id]
            step.outputs = {**step.outputs, "tasks_lost": lost}
            step.external_task_id = None
            status.move(s, step, "pending", MODULE, step.error)
            return "step:later"
        step.error = f"{str(e)[:400]} — no retries left"
        status.move(s, step, "failed", MODULE, step.error)
        return "step:failed"
    except AdapterError as e:
        step.error = str(e)[:500]
        status.move(s, step, "failed", MODULE, step.error)
        return "step:failed"
    except Exception as e:  # noqa: BLE001
        if transient(e):  # network or gateway while polling: the task is alive — ask again next tick
            return "step:running"
        raise
    if res is None:
        return "step:running"
    _store(s, job, step, res)
    if res.usd:
        step.cost_usd = res.usd
        job.cost_usd = (job.cost_usd or Decimal(0)) + Decimal(str(res.usd))
        costs.record(s, MODULE, generators.service(c), res.usd, 1, "runs", character_id=job.character_id,
                     job_id=job.id, step_id=step.id,
                     meta={"generator": c["id"], "purpose": job.purpose, **res.meta})  # fmt: skip
    status.move(s, step, "done", MODULE)
    return "step:done"


# ── Gates ────────────────────────────────────────────────────────────────────────────────────────────────────


def open_gate(s: Session, job: Job, spec: dict[str, Any], rows: list[JobStep], n: int) -> str:
    prev = next(r for r in reversed(rows) if r.status == "done" and r.outputs.get("files"))
    shown = latest(rows, spec["show"]) if spec.get("show") else {}
    judged = [shown[k] for k in spec.get("results", spec.get("show", [])) if k in shown]  # what the owner approves
    ids = [a for r in judged for a in r.outputs.get("assets", [])[:1]] or prev.outputs.get("assets", [])
    gate = spec["gate"]
    video_auto = gate == "video" and job.purpose == "production" and video_gate_open(s, job.character_id)
    auto = video_auto or (job.purpose == "production" and gate in knowledge().settings.producer.get("auto_gates", []))
    step = JobStep(job_id=job.id, n=n, step=spec["id"], kind="gate", tool=gate, inputs={"assets": ids},
                   status="waiting")  # fmt: skip
    status.created(s, step, MODULE)
    if auto:  # the gate passes without a card
        step.outputs = {"auto": True, **({"video_auto": True} if video_auto else {})}
        why = "video gate opens by code after the first posts" if video_auto else "gate without a card (settings)"
        status.move(s, step, "approved", MODULE, why)
        if video_auto:  # the finished video passed the code checks — approved; the owner can still veto the package
            for aid in ids:
                a = s.get(Asset, aid)
                a.final, a.tech = True, {**(a.tech or {}), "auto_gate": True}
                if a.status in ("new", "ok"):
                    status.move(s, a, "review", MODULE)
                if a.status == "review":
                    status.move(s, a, "approved", MODULE, why)
        return "gate:auto"
    for aid in ids:
        a = s.get(Asset, aid)
        a.final = True
        if a.status in ("new", "ok"):  # a frame kept after a partial album redo is already under review
            status.move(s, a, "review", MODULE)
    if gate == "frames":
        text, media = frames_card(s, job, prev)
    elif spec.get("show"):
        text, media = show_card(job, spec, shown, rows)
    else:
        text, media = gate_card(job, gate, prev, rows)
    cards.card(s, MODULE, ("job_step", step.id), gate, text, kind=card_kind(media), media=media,
               now=job.purpose == "test")  # fmt: skip
    status.move(s, job, "waiting_owner", MODULE, f"gate {spec['id']}")
    return "gate:opened"


def video_gate_open(s: Session, character_id: str) -> bool:
    """The finished-video gate opens by code after `producer.video_gate_auto_after_posts` posted videos of the
    character. 0 or empty — the gate always waits for the owner."""
    from core.models import Publication

    need = int(knowledge().settings.producer.get("video_gate_auto_after_posts") or 0)
    if need <= 0:
        return False
    q = select(func.count()).select_from(Publication)
    return (s.scalar(q.where(Publication.character_id == character_id, Publication.status == "posted")) or 0) >= need


def latest(rows: list[JobStep], ids: list[str]) -> dict[str, JobStep]:
    """The last finished result of every named step (after a redo — the new one)."""
    out: dict[str, JobStep] = {}
    for r in rows:
        if r.step in ids and r.status in ("done", "approved") and r.outputs.get("files"):
            out[r.step] = r
    return {i: out[i] for i in ids if i in out}


def show_card(job: Job, spec: dict[str, Any], shown: dict[str, JobStep], rows: list[JobStep]) -> tuple[str, list[str]]:
    """Gate card with the results of several steps in order (`show`) and step captions (`labels`)."""
    labels = spec.get("labels") or {}
    lines, media = [], []
    for sid in spec["show"]:
        name = labels.get(sid, sid)
        if sid in shown:
            media.append(shown[sid].outputs["files"][0])
            lines.append(f"{len(media)} — {name}")
        elif failed := [r for r in rows if r.step == sid and r.status == "failed"]:
            lines.append(f"✖ {name}: failed — {(failed[-1].error or '')[:160]}")
    if r := (job.params or {}).get("story"):  # story from one donor: donor, idea, caption
        lines.append(f"Donor video: {r.get('url')} (@{r.get('author')})")
        if r.get("title"):
            idea = f" (idea {job.idea_id})" if job.idea_id else ""
            lines.append(f"Script{idea}: «{r['title']}». {r.get('mechanism') or ''}")
            lines.append(f"Caption: {r.get('caption') or ''}")
    cost = f" Job cost ${float(job.cost_usd or 0):.2f}." if job.cost_usd else ""
    text = f"{spec.get('title', '🧪 Check')} · job {job.id}\n" + "\n".join(lines) + f"\n{spec.get('ask', '')}{cost}"
    return text.strip(), media


def card_kind(media: list[str]) -> str:
    """Gate message kind: several files — album, one video — video, one image — photo, no files — text."""
    if len(media) > 1:
        return "album"
    if media:
        return "video" if media[0].lower().endswith((".mp4", ".mov", ".webm")) else "photo"
    return "text"


def gate_card(job: Job, gate: str, prev: JobStep, rows: list[JobStep]) -> tuple[str, list[str]]:
    """Plain gate album: a frame gate shows the donor, the donor frame and the character frame; a video gate shows the
    donor and the result."""
    done = _media(rows)
    video = job.params.get("inputs", {}).get("video")
    result = prev.outputs.get("files", [])
    if gate in ("frame", "photo"):
        media = [m for m in (video, done.get("best_frame"), *result) if m]
        text = (f"🖼 Frame · job {job.id}\nIn order: donor, donor frame, character frame.\n"
                "👍 — make the video. 👎 — a frame reason (redo with another seed) or a source reason.")  # fmt: skip
    else:
        media = [m for m in (video, *result) if m]
        text = (f"🎬 Video · job {job.id}\nIn order: donor, result. Job cost ${float(job.cost_usd or 0):.2f}.\n"
                "👍 — to the package. 👎 — reason.")  # fmt: skip
    return text, media


def on_reject(s: Session, job: Job, spec: dict[str, Any], gate_row: JobStep, rows: list[JobStep]) -> str:
    """👎 on a gate: the reason group (frame or source) picks the recipe rule — redo a step, redo shots or fail."""
    rule = spec.get("on_reject", {})
    d = s.get(Decision, gate_row.outputs.get("decision_id")) if gate_row.outputs.get("decision_id") else None
    groups = {r.split(".")[0] for r in (d.reasons if d else [])} or {"any"}
    action = next((rule[g] for g in groups if g in rule), rule.get("any", "fail"))
    if isinstance(action, dict) and "redo" in action:
        group = next(iter(groups - {"any"}), "frame")
        redo = parse_numbers(d.text if d else "", group, [x["n"] for x in job.params.get("shots", [])])
        target = next(x for x in steps_of(job) if x["id"] == action["redo"])
        return fanout(s, job, target, _next_n(s, job), redo=redo, max_redo=int(action.get("max", 2)))
    if isinstance(action, dict) and "retry" in action:
        target = action["retry"]
        tries = sum(1 for r in rows if r.step == target)
        if tries <= int(action.get("max", 1)):
            spec_t = next(x for x in steps_of(job) if x["id"] == target)
            return start(s, job, spec_t, rows)
        return _finish(s, job, "failed", f"{spec['id']}: 👎 after {tries} attempts")
    reasons = ", ".join(d.reasons) if d and d.reasons else "no reason"
    return _finish(s, job, "failed", f"{spec['id']}: 👎 ({reasons})")


def handle_decisions(s: Session) -> int:
    """Owner decisions on Producer gates."""
    n = 0
    rows = s.scalars(
        select(TelegramInbox)
        .where(TelegramInbox.module == MODULE, TelegramInbox.action == "decision", TelegramInbox.handled.is_(False))
        .order_by(TelegramInbox.id)
    ).all()
    for item in rows:
        d = s.get(Decision, int(item.payload))
        if d and d.subject_type == "job_step":
            _gate_decision(s, d)
        item.handled = True
        n += 1
    s.flush()
    return n


def _gate_decision(s: Session, d: Decision) -> None:
    step = s.get(JobStep, int(d.subject_id), with_for_update=True)
    if step is None or step.status != "waiting":
        return  # changed mind after the job moved on — the decision history stays in `decisions`
    job = s.get(Job, step.job_id, with_for_update=True)
    ok = d.verdict == "approve"
    step.outputs = {**step.outputs, "decision_id": d.id}
    status.move(s, step, "approved" if ok else "rejected", "owner", ", ".join(d.reasons) or None)
    if ok or step.tool != "frames":  # 👎 on an album affects only the named numbers — new frames replace them
        for aid in step.inputs.get("assets", []):
            a = s.get(Asset, aid)
            if a.status == "review":
                status.move(s, a, "approved" if ok else "rejected", "owner")
    if job.status == "waiting_owner":
        status.move(s, job, "running", MODULE, "owner decision")


def gate_timeouts(s: Session, at: datetime) -> int:
    """A gate without an answer for gate_timeout_days of working time cancels the job. Machine downtime does not
    count."""
    from core import worktime

    days = knowledge().settings.producer["gate_timeout_days"]
    limit = days * 86400
    rows = [
        x
        for x in s.scalars(
            select(JobStep).where(
                JobStep.kind == "gate", JobStep.status == "waiting", JobStep.created_at < at - timedelta(days=days)
            )
        )
        if worktime.worked(s, MODULE, x.created_at, at) >= limit
    ]
    for step in rows:
        status.move(s, step, "cancelled", MODULE, f"no answer for {days} days")
        job = s.get(Job, step.job_id, with_for_update=True)
        if job.status in ACTIVE:
            _finish(s, job, "cancelled", f"gate without an answer for {days} days")
    return len(rows)


def file_of(s: Session, asset_id: int) -> Path:
    return Path(s.get(Asset, asset_id).path)


# ── Assembly job ─────────────────────────────────────────────────────────────────────────────────────────────


RECIPE_OF = {"frame": "shot_frame", "video": "shot_video"}
SOURCE_WORDS = ("source", "donor")


def parse_numbers(text: str | None, group: str, known: list[int]) -> dict[int, str]:
    """The owner's reply to an album: "2 4 light; 5 source" → {2: frame, 4: frame, 5: source}. Parts are split by ";"
    or a new line; the word "source" or "donor" in a part switches its numbers to the source group. No numbers — all
    shots."""
    import re

    out: dict[int, str] = {}
    for part in re.split(r"[;\n]", text or ""):
        g = "source" if any(w in part.lower() for w in SOURCE_WORDS) else group
        for num in re.findall(r"\d+", part):
            if int(num) in known:
                out[int(num)] = g
    return out or dict.fromkeys(known, group)


def children(s: Session, job: Job, phase: str) -> dict[int, Job]:
    """The last attempt of every shot of a phase."""
    found: dict[int, Job] = {}
    for c in s.scalars(select(Job).where(Job.parent_id == job.id).order_by(Job.id)):
        shot = (c.params or {}).get("shot") or {}
        if shot.get("phase") == phase:
            found[shot["n"]] = c
    return found


def last_file(s: Session, job: Job) -> tuple[str | None, list[int]]:
    """The final file of a shot job and its assets: the last finished step with files."""
    row = s.scalars(
        select(JobStep)
        .where(JobStep.job_id == job.id, JobStep.status.in_(("done", "approved")))
        .order_by(JobStep.n.desc())
    ).first()
    while row is not None and not row.outputs.get("files"):
        row = s.scalars(
            select(JobStep)
            .where(JobStep.job_id == job.id, JobStep.status.in_(("done", "approved")), JobStep.n < row.n)
            .order_by(JobStep.n.desc())
        ).first()
    return (row.outputs["files"][0], row.outputs.get("assets", [])) if row else (None, [])


def _child(s: Session, job: Job, shot: dict[str, Any], phase: str, attempt: int, donor: int) -> Job | None:
    """A shot job. Frame: the donor shot and the character; video: the approved frame and the same donor shot."""
    from core.models import Shot

    k = shot["n"]
    donors = shot.get("donors") or []
    if donor >= len(donors):
        return None
    base = dict(job.params.get("inputs") or {})
    src = s.get(Shot, donors[donor])
    inputs = {**base, "video": src.file if src else None, "seed": int(base.get("seed", 0)) + k * 100 + attempt}
    if phase == "frame":
        if shot.get("outfit"):
            inputs["outfit_change"] = shot["outfit"]
    else:
        frame_job = children(s, job, "frame").get(k)
        frame, _ = last_file(s, frame_job) if frame_job else (None, [])
        video = (frame_job.params.get("inputs") or {}).get("video") if frame_job else None
        tail = knowledge().settings.director.casting.get("tail_margin_s", 0.8)
        inputs.update(frame=frame, video=video, seconds=float(shot.get("seconds", 3.0)) + tail)
    rid = RECIPE_OF[phase]
    c = Job(
        character_id=job.character_id,
        recipe_id=rid,
        recipe_version=knowledge().version(f"recipes/{rid}.yaml"),
        purpose=job.purpose,
        parent_id=job.id,
        child_key=f"{k}:{phase}:{attempt}",
        params={
            "inputs": inputs,
            "generators": job.params.get("generators") or {},
            "shot": {"n": k, "phase": phase, "attempt": attempt, "donor": donor, "shot_id": donors[donor]},
        },
    )
    status.created(s, c, MODULE, f"shot {k} of job {job.id}")
    return c


def fanout(
    s: Session, job: Job, spec: dict[str, Any], n: int, redo: dict[int, str] | None = None, max_redo: int = 2
) -> str:
    """Shot jobs of a phase. Without redo — the missing ones; with redo — new attempts of the named numbers only: a
    frame reason keeps the donor and changes the seed, a source reason takes the next donor. A shot that ran out of
    attempts or donors is dropped."""
    phase = spec["fanout"]
    current = children(s, job, phase)
    made, dropped = {}, list((job.params or {}).get("dropped", []))
    for shot in job.params.get("shots", []):
        k = shot["n"]
        if k in dropped or (phase == "video" and shot.get("kind", "motion") != "motion"):
            continue
        cur = current.get(k)
        if cur is None:
            c = _child(s, job, shot, phase, 1, 0)
        elif redo and k in redo:
            prev = cur.params["shot"]
            attempt = prev["attempt"] + 1
            donor = prev["donor"] + (1 if redo[k] == "source" else 0)
            c = _child(s, job, shot, phase, attempt, donor) if attempt <= 1 + max_redo else None
        else:
            continue
        if c is None:
            dropped.append(k)
        else:
            made[k] = c.id
    job.params = {**job.params, "dropped": dropped}
    step = JobStep(job_id=job.id, n=n, step=spec["id"], kind="fanout", tool=phase,
                   inputs={"redo": {str(k): v for k, v in (redo or {}).items()}},
                   outputs={"children": {str(k): v for k, v in made.items()}, "dropped": dropped},
                   status="pending")  # fmt: skip
    status.created(s, step, MODULE)
    status.move(s, step, "running", MODULE)
    status.move(s, step, "done", MODULE, f"shot jobs {len(made)}, dropped {len(dropped)}")
    return _enough(s, job) or "fanout:done"


def _enough(s: Session, job: Job) -> str | None:
    """Fewer shots left than the format minimum — the job fails."""
    total = len(job.params.get("shots", []))
    left = total - len(job.params.get("dropped", []))
    if left < int(job.params.get("min_shots", 1)):
        return _finish(s, job, "failed", f"{left} shots left, {job.params.get('min_shots', 1)} needed")
    return None


def open_join(s: Session, job: Job, spec: dict[str, Any], n: int) -> str:
    step = JobStep(job_id=job.id, n=n, step=spec["id"], kind="join", tool=spec["join"], status="pending")
    status.created(s, step, MODULE)
    status.move(s, step, "running", MODULE)
    return poll_join(s, job, spec, step)


def poll_join(s: Session, job: Job, spec: dict[str, Any], step: JobStep) -> str:
    """Wait for the shot jobs of a phase. Done — files by number; a failed shot is dropped if the recipe allows it and
    enough shots are left, otherwise the job fails."""
    target = next(x for x in steps_of(job) if x["id"] == spec["join"])
    phase = target["fanout"]
    current = children(s, job, phase)
    if job.cancel_requested:
        for c in current.values():
            if c.status in ACTIVE:
                c.cancel_requested = True
    if any(c.status in ACTIVE for c in current.values()):
        return "join:waiting"
    dropped = list(job.params.get("dropped", []))
    by_n: dict[str, str] = {}
    assets: list[int] = []
    for k, c in sorted(current.items()):
        if k in dropped:
            continue
        if c.status != "done":
            if not (spec.get("on_fail") or {}).get("drop"):
                step.error = f"shot {k}: {c.error or c.status}"
                status.move(s, step, "failed", MODULE, step.error)
                return "join:failed"
            dropped.append(k)
            continue
        f, ids = last_file(s, c)
        if f:
            by_n[str(k)] = f
            assets += ids[:1]
    job.params = {**job.params, "dropped": dropped}
    if failed := _enough(s, job):
        return failed
    step.outputs = {"files": list(by_n.values()), "assets": assets, "by_n": by_n, "dropped": dropped}
    status.move(s, step, "done", MODULE, f"shots {len(by_n)}")
    return "join:done"


def frames_card(s: Session, job: Job, prev: JobStep) -> tuple[str, list[str]]:
    """Album of numbered frames. More than 10 frames — one grid image: a Telegram album holds at most 10."""
    by_n = prev.outputs.get("by_n") or {}
    shots = {str(x["n"]): x for x in job.params.get("shots", [])}
    lines = []
    for k in by_n:
        x = shots.get(k, {})
        what = x.get("action") or x.get("place") or ""
        kind = "video" if x.get("kind", "motion") == "motion" else "photo"
        lines.append(f"{k} — {kind}" + (f": {what}" if what else ""))
    media = list(by_n.values())
    if len(media) > 10:
        media = [str(grid(media, list(by_n), prev))]
    text = (
        f"🎞 Frames · job {job.id}\n" + "\n".join(lines) + "\n\n👍 — make the shot videos. 👎 — «Numbers — redo the "
        "frame» or «Numbers — another donor» and the numbers as text: «2 4» or «2 4 light; 5 source»."
    )
    return text, media


def grid(files: list[str], labels: list[str], prev: JobStep) -> Path:
    """A grid of numbered frames in one image."""
    from PIL import Image, ImageDraw

    w, h, cols = 360, 640, 4
    rows = -(-len(files) // cols)
    sheet = Image.new("RGB", (cols * w, rows * h), "white")
    draw = ImageDraw.Draw(sheet)
    for i, (f, label) in enumerate(zip(files, labels, strict=True)):
        img = Image.open(f).convert("RGB").resize((w, h))
        x, y = (i % cols) * w, (i // cols) * h
        sheet.paste(img, (x, y))
        draw.rectangle((x, y, x + 56, y + 40), fill="black")
        draw.text((x + 14, y + 10), label, fill="white")
    out = Path(files[0]).parent / f"frames_grid_{prev.id}.jpg"
    sheet.save(out, quality=90)
    return out


# ── Commands ─────────────────────────────────────────────────────────────────────────────────────────────────


def cancel(s: Session, job_ids: list[int], why: str) -> list[str]:
    """Cancel jobs and their shots on a step boundary: a paid task is finished first."""
    out = []
    for jid in job_ids:
        job = s.get(Job, jid, with_for_update=True)
        if job is None or job.status not in ACTIVE:
            out.append(f"{jid}: not active — skipped")
            continue
        for c in [job, *s.scalars(select(Job).where(Job.parent_id == jid))]:
            if c.status in ACTIVE:
                c.cancel_requested = True
        events.log(s, MODULE, "info", "cancel", f"job {jid}: cancel — {why}", {"job_id": jid})
        out.append(f"{jid}: cancel requested")
    s.flush()
    return out


def over_cap(s: Session, service: str) -> bool:
    """Spend cap per provider (producer.spend_caps): recorded costs since `since` plus tasks still running (estimated
    by inflight_usd). Reached — new tasks wait, one alert."""
    caps = knowledge().settings.producer.get("spend_caps") or {}
    cap = caps.get(service)
    if not cap:
        return False
    from core.models import Cost

    since = datetime.fromisoformat(str(caps["since"]))
    spent = float(
        s.scalar(select(func.coalesce(func.sum(Cost.usd), 0)).where(Cost.service == service, Cost.created_at >= since))
        or 0
    )
    running = 0
    for r in s.scalars(select(JobStep).where(JobStep.kind == "generator", JobStep.status == "running")):
        try:
            running += generators.service(generators.card(r.inputs["source"])[0]) == service
        except KeyError, ValueError, LookupError:
            continue
    total = spent + running * float((caps.get("inflight_usd") or {}).get(service, 0.3))
    if total < float(cap):
        return False
    events.alert_once(s, f"cap:{service}", MODULE,
                      f"spend cap {service} ${float(cap):.0f} reached (${total:.2f} since {str(caps['since'])[:16]}) "
                      "— new tasks wait", data={"spent": spent, "running": running})  # fmt: skip
    return True


# ── Story from one donor ─────────────────────────────────────────────────────────────────────────────────────


STORY_STEPS = [  # donor shots → character frames → Wan → montage cut like the donor's cuts → owner gate
    {"id": "frames", "fanout": "frame"},
    {"id": "frames_done", "join": "frames", "on_fail": {"drop": True}},
    {
        "id": "frames_gate",
        "gate": "frames",
        "on_reject": {"frame": {"redo": "frames", "max": 2}, "source": {"redo": "frames", "max": 2}},
    },
    {"id": "clips", "fanout": "video"},
    {"id": "clips_done", "join": "clips", "on_fail": {"drop": True}},
    {"id": "montage", "tool": "montage", "params": {"clips": "clips_done.by_n", "shots": "input.shots"}},
    {
        "id": "result_gate",
        "gate": "video",
        "show": ["montage"],
        "labels": {"montage": "story from one donor — cuts like the original; the donor's sound goes to the package"},
        "title": "🎬 Story from one donor",
        "ask": "👍 — to the package. 👎 — reason.",
        "on_reject": {"any": "fail"},
    },
]


def story_cost(plan: list[dict[str, Any]]) -> dict[str, float]:
    """Price estimate of a story: Wan by shot seconds plus a tail margin, one Gemini frame prep and one Krea frame per
    shot."""
    k = knowledge()
    wan = float(k.tools["wan_soft"].price.get("usd_per_second", 0.026))
    prep = float(k.tools["gemini_prep"].price.get("usd_per_image", 0.039))
    krea = float(k.tools["krea_swap"].price.get("usd_per_run", 0.0))
    tail = float(k.settings.director.casting.get("tail_margin_s", 0.8))
    out = {
        "wan": round(sum(wan * (float(x["seconds"]) + tail) for x in plan), 2),
        "photos": round((prep + krea) * len(plan), 2),
    }
    out["total"] = round(out["wan"] + out["photos"], 2)
    return out


def story_job(
    s: Session,
    plan: list[dict[str, Any]],
    meta: dict[str, Any],
    character_id: str,
    purpose: str = "test",
    idea_id: int | None = None,
) -> Job:
    """Job: a story from one donor video. plan — the donor's shots in order: {n, donors: [shot], seconds, text,
    outfit}. Each shot: donor frame → prep → Krea → Wan; montage by motion windows; video gate. The script's makeup
    goes into the Krea prompt addition. The donor shots are marked as used."""
    from brain import donors
    from producer import prompter
    from producer.inputs import character_inputs

    shots = [{**x, "kind": "motion"} for x in plan]
    base, mk = character_inputs(s, character_id), meta.get("makeup") or ""
    inputs = {**base, "shots": shots, "makeup": mk, "extra_prompt": prompter.with_makeup(base["extra_prompt"], mk)}
    job = Job(
        character_id=character_id,
        idea_id=idea_id,
        recipe_id="story_one_donor",
        recipe_version="v1",
        purpose=purpose,
        params={
            "steps": STORY_STEPS,
            "shots": shots,
            "min_shots": len(shots) if len(shots) <= 2 else len(shots) - 1,
            "inputs": inputs,
            "story": meta,
        },
    )
    status.created(s, job, MODULE, f"story from one donor: video {meta.get('exemplar_id')}")
    if purpose == "production":
        donors.mark_used(s, [d for x in shots for d in x["donors"][:1]], character_id, idea_id, job.id)
    return job
