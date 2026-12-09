"""Demo without any keys (`make demo`): the main path of the machine — a repeat of one library video — on fake
generators. It prints every Telegram message the owner would get.

The library video and the generators are fakes (a generated test clip; RunningHub and Gemini answer with it), so the
"character frame" and the "video" are the same test picture — the point is the path, the cards and the files. Real
generation needs the RunningHub keys: docs/runninghub.md.
"""

from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from brain import dispatcher, repeat
from core import clock
from core.models import Asset, Idea, Job, TelegramOutbox
from producer import engine, generators
from producer.adapters.base import Result
from producer.tools import runner
from tests.test_creative_ideas import mila, open_slot  # noqa: F401
from tests.test_engine import decide, fake  # noqa: F401 — fake is a fixture
from tests.test_repeat import VideoFake, library_video, ticks, until_gate


def show(title: str, text: str) -> None:
    print(f"\n{'─' * 100}\n{title}\n{'─' * 100}\n{text}")


def last_card(s: Session) -> TelegramOutbox:
    return s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id.desc())).first()


@pytest.mark.usefixtures("fake")
def test_demo(s: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ex = library_video(s, tmp_path)  # a library video the Researcher found, broke down and marked as makeable
    ad = VideoFake(tmp_path, Path(ex.files["video"]))
    monkeypatch.setattr(generators, "adapter", lambda c: ad)
    monkeypatch.setitem(runner.TOOLS, "best_frame", lambda i, o, p: Result(files=[Path(i["video"])]))
    monkeypatch.setitem(runner.TOOLS, "video_checks", lambda i, o, p: Result(files=[Path(i["media"])]))
    slot = open_slot(s)  # the daily plan: a posting slot for the character's TikTok

    assert repeat.tick(s, clock.now()) == 1
    idea = s.scalar(select(Idea).order_by(Idea.id.desc()))
    show(
        f"Brain: repeat idea {idea.id} (approved at once, no card)",
        f"{idea.content['title']} — {ex.url}\ncompatibility with the character: "
        f"{idea.score_snapshot['compatibility']:.2f}\nwhy this video: the recipe can make it, the person is close to "
        "the character, English or no words, no on-screen text, no mirror, upright, with sound, never used before",
    )
    assert dispatcher.assign(s, clock.now()) == 1
    job = s.scalar(select(Job).where(Job.idea_id == idea.id))
    show(f"Producer job {job.id} in slot {slot.id}", " → ".join(x["id"] for x in engine.steps_of(job)))

    g = until_gate(s)
    card = last_card(s)
    show("Telegram → owner: card 1, the frame", card.text + f"\n[attached: {len(card.media)} files]")
    decide(s, ("job_step", g[0].id), "frame", "approve")
    print("\nowner: 👍 — transfer it")
    ticks(2)

    g = until_gate(s)
    card = last_card(s)
    show("Telegram → owner: card 2, the finished video", card.text + f"\n[attached: {len(card.media)} files]")
    decide(s, ("job_step", g[0].id), "video", "approve")
    print("\nowner: 👍 — to the post")
    ticks(3)

    s.refresh(job)
    final = s.scalars(select(Asset).where(Asset.job_id == job.id).order_by(Asset.id.desc())).first()
    info = runner.probe(Path(final.path))
    show(
        f"Job {job.id}: {job.status}",
        f"final video: {final.path}\n{info['width']}×{info['height']}, {info['duration']:.1f} s, sound: {info['audio']}"
        "\nNext the dispatcher puts it into the slot and the Distributor makes the post package.",
    )
    assert job.status == "done" and (info["width"], info["height"]) == (1080, 1920)
