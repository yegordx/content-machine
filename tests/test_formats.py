"""Formats: format knowledge is read and checked, seed formats go to the database, the database keeps the rules of
shots and assembly jobs."""

import shutil
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import status
from core.knowledge import KNOWLEDGE_DIR, KnowledgeError, load, sync_formats
from core.models import Exemplar, Format, Idea, Job, JobStep, Shot, StatusLog
from tests.factories import character, job_with_step

SEEDS = {
    "single",
    "day_in_life",
    "pov_scene",
    "grwm",
    "expectation_reality",
    "beat_transition",
    "photo_dump",
    "quiet_story",
    "how_i_feel",
}


@pytest.fixture
def kdir(tmp_path: Path) -> Path:
    """A copy of knowledge/ the test may break."""
    return Path(shutil.copytree(KNOWLEDGE_DIR, tmp_path / "knowledge"))


def edit_yaml(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def log_of(s: Session, entity: str, entity_id: str) -> list[tuple[str | None, str]]:
    q = select(StatusLog).where(StatusLog.entity == entity, StatusLog.entity_id == entity_id).order_by(StatusLog.id)
    return [(r.from_status, r.to_status) for r in s.scalars(q)]


def exemplar(s: Session, post_id: str) -> Exemplar:
    ex = Exemplar(platform="tiktok", post_id=post_id, url="u")
    s.add(ex)
    s.flush()
    return ex


# ── Knowledge ───────────────────────────────────────────────────────────────────────────────────────────────────


def test_seed_formats_load() -> None:
    k = load()
    assert set(k.formats) == SEEDS
    assert k.formats["single"].family == "single" and k.formats["single"].start_status == "main"
    assert {f.family for f in k.formats.values() if f.id != "single"} == {"story"}
    assert "sketch" in k.formats["how_i_feel"].tone  # a format the character's limits may exclude
    d = k.settings.director
    assert d.families == {"single": "video_by_example", "story": "story_video"}
    assert d.shots.motion_min_s == 1.5


@pytest.mark.parametrize(
    ("file", "change", "expected"),
    [
        ("formats/day_in_life.yaml", lambda d: d.update(tone=["grumpy"]), "unknown tone"),
        ("formats/day_in_life.yaml", lambda d: d["fits"].update(categories=["cooking"]), "unknown categories"),
        ("formats/day_in_life.yaml", lambda d: d["shots"].update(seconds=[1.5, 9.0]), "outside the limits"),
        ("formats/photo_dump.yaml", lambda d: d["shots"].update(seconds=[0.8, 1.2]), "a motion shot needs"),
        ("formats/grwm.yaml", lambda d: d["shots"].update(count=[9, 12]), "shot kinds give"),
        ("formats/grwm.yaml", lambda d: d["shots"]["kinds"].update(motion=[4, 2]), "invalid range"),
        ("formats/grwm.yaml", lambda d: d["story"].update(rules=[]), "story.rules"),
        ("formats/grwm.yaml", lambda d: d["edit"].update(cut="jump"), "edit.cut"),
        (
            "formats/single.yaml",
            lambda d: d["shots"].update(count=[1, 2], kinds={"motion": [1, 2]}),
            "exactly one shot",
        ),
        ("formats/pov_scene.yaml", lambda d: d.update(id="pov"), "does not match the file name"),
        ("settings.yaml", lambda d: d["director"]["shots"].update(motion_min_s=8.0), "motion_min_s"),
        ("settings.yaml", lambda d: d["director"].update(families={"story": "story_video"}), "families"),
    ],
)
def test_broken_formats_are_caught(kdir: Path, file: str, change, expected: str) -> None:
    edit_yaml(kdir / file, change)
    with pytest.raises(KnowledgeError) as e:
        load(kdir)
    assert any(expected in p for p in e.value.problems), e.value.problems


# ── Seed formats in the database ───────────────────────────────────────────────────────────────────────────────


def test_sync_formats_seeds_and_waits_for_story_recipe(s: Session) -> None:
    k = load()
    assert sync_formats(s, k) == {"total": 9, "new": 9, "updated": 0, "promoted": 1}
    rows = {r.id: r for r in s.scalars(select(Format))}
    assert rows["single"].status == "main"  # the video_by_example recipe exists
    assert {r.status for i, r in rows.items() if i != "single"} == {"candidate"}  # no story_video recipe yet
    assert rows["day_in_life"].definition["title"] == "Day in my life"
    assert rows["day_in_life"].version == k.version("formats/day_in_life.yaml")
    assert log_of(s, "formats", "single") == [(None, "candidate"), ("candidate", "main")]
    assert sync_formats(s, k) == {"total": 9, "new": 0, "updated": 0, "promoted": 0}


def test_sync_formats_updates_definition_and_keeps_status(s: Session, kdir: Path) -> None:
    sync_formats(s, load(kdir))
    edit_yaml(kdir / "formats/grwm.yaml", lambda d: d.update(about="new description"))
    assert sync_formats(s, load(kdir))["updated"] == 1
    row = s.get(Format, "grwm")
    assert row.definition["about"] == "new description" and row.status == "candidate"


def test_story_formats_go_to_trial_once_recipe_exists(s: Session, kdir: Path) -> None:
    edit_yaml(kdir / "settings.yaml", lambda d: d["director"]["families"].update(story="video_by_example"))
    assert sync_formats(s, load(kdir))["promoted"] == 9
    assert s.get(Format, "day_in_life").status == "trial"
    assert log_of(s, "formats", "day_in_life") == [(None, "candidate"), ("candidate", "trial")]


# ── Database rules ─────────────────────────────────────────────────────────────────────────────────────────────


def test_format_and_shot_lifecycles(s: Session) -> None:
    f = status.created(s, Format(id="x_fmt", title="X", family="story", version="v"), "knowledge")
    assert f.status == "candidate" and f.origin == "seed"
    for new in ("trial", "main", "retired", "trial"):
        status.move(s, f, new, "brain")
    with pytest.raises(status.TransitionError):
        status.move(s, f, "candidate", "brain")

    sh = status.created(s, Shot(exemplar_id=exemplar(s, "sh1").id, t0=1.0, t1=4.0), "researcher")
    assert sh.status == "new" and sh.origin == "donor"
    status.move(s, sh, "described", "researcher")
    status.move(s, sh, "ready", "researcher")
    with pytest.raises(status.TransitionError):
        status.move(s, sh, "new", "researcher")


@pytest.mark.parametrize("bad", ["no_source", "both_sources", "empty_span"])
def test_shot_needs_one_source_and_positive_span(s: Session, bad: str) -> None:
    ex = exemplar(s, "sh2")
    job, _ = job_with_step(s)
    asset_id = None
    if bad == "both_sources":
        from core.models import Asset

        a = Asset(character_id=job.character_id, kind="video", path="x.mp4", job_id=job.id)
        s.add(a)
        s.flush()
        asset_id = a.id
    shot = {
        "no_source": Shot(t0=0.0, t1=1.0),
        "both_sources": Shot(exemplar_id=ex.id, asset_id=asset_id, t0=0.0, t1=1.0),
        "empty_span": Shot(exemplar_id=ex.id, t0=3.0, t1=3.0),
    }[bad]
    with pytest.raises(IntegrityError), s.begin_nested():
        s.add(shot)
        s.flush()


def test_shot_cut_once_per_start(s: Session) -> None:
    ex = exemplar(s, "sh3")
    s.add(Shot(exemplar_id=ex.id, t0=0.0, t1=2.0))
    s.flush()
    with pytest.raises(IntegrityError), s.begin_nested():
        s.add(Shot(exemplar_id=ex.id, t0=0.0, t1=3.0))
        s.flush()


def test_child_job_is_created_once_per_key(s: Session) -> None:
    c = character(s)
    parent = Job(character_id=c.id, recipe_id="story_video", recipe_version="t", status="running")
    s.add(parent)
    s.flush()

    def child(key: str) -> Job:
        return Job(character_id=c.id, recipe_id="shot_frame", recipe_version="t", parent_id=parent.id, child_key=key)

    s.add(child("1:frame:1"))
    s.flush()
    with pytest.raises(IntegrityError), s.begin_nested():
        s.add(child("1:frame:1"))
        s.flush()
    s.add(child("1:frame:2"))
    s.flush()
    assert len(s.scalars(select(Job).where(Job.parent_id == parent.id)).all()) == 2


def test_fanout_and_join_steps_are_allowed(s: Session) -> None:
    job, _ = job_with_step(s)
    for n, kind in ((2, "fanout"), (3, "join")):
        s.add(JobStep(job_id=job.id, n=n, step=kind, kind=kind, tool=kind, status="pending"))
    s.flush()
    with pytest.raises(IntegrityError), s.begin_nested():
        s.add(JobStep(job_id=job.id, n=4, step="x", kind="agent", tool="x", status="pending"))
        s.flush()


def test_idea_points_to_known_format(s: Session) -> None:
    sync_formats(s, load())
    c = character(s)

    def idea(format_id: str) -> Idea:
        return Idea(
            character_id=c.id,
            platform="tiktok",
            recipe_id="video_by_example",
            recipe_version="t",
            card_version=1,
            format_id=format_id,
        )

    s.add(idea("single"))
    s.flush()
    with pytest.raises(IntegrityError), s.begin_nested():
        s.add(idea("nope"))
        s.flush()
