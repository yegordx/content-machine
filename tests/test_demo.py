"""Demo without any keys (`make demo`): the pipeline from a breakout video to a production job, on a fake Gemini.

It prints every Telegram message the owner would get. Generation itself (frames and videos) needs RunningHub — see
docs/runninghub.md; the engine path after the job is covered by tests/test_assembly.py and tests/test_reliability.py.
"""

from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from brain import dispatcher
from brain import ideas as creative
from core import clock, status
from core.models import Job
from tests.test_creative_ideas import breakdown, gem, library, mila, open_slot, outbox, script_for  # noqa: F401


def show(title: str, text: str) -> None:
    print(f"\n{'─' * 100}\n{title}\n{'─' * 100}\n{text}")


@pytest.mark.usefixtures("mila")
def test_demo(s: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    donor = library(s, tmp_path, plans=3)  # a library video with 3 ready shots (Researcher's work)
    source = breakdown(s, tmp_path, x=6.0)  # another author's breakout video, broken down by Gemini
    call, _ = gem(script_for(donor, texts=["pov: he said 5 minutes", "", "ready for nothing"]))
    monkeypatch.setattr("core.gemini.json_call", call)

    idea = creative.propose(s, source)  # the scriptwriter picks the donor and writes the video; the critic checks it
    assert idea is not None
    for m in outbox(s):
        show(f"Telegram → owner ({m.kind})", m.text + (f"\n[attached: {m.media}]" if m.media else ""))

    status.move(s, idea, "approved", "owner", "👍 in Telegram")
    slot = open_slot(s)
    assert dispatcher.assign(s, clock.now()) == 1
    job = s.scalar(select(Job).where(Job.idea_id == idea.id))
    steps = " → ".join(x.get("id") for x in job.params["steps"])
    shots = "\n".join(f"  {x['n']}. {x['seconds']:g} s, donor shot {x['donors'][0]}, text «{x['text']}»"
                      for x in job.params["shots"])  # fmt: skip
    show(
        f"Producer job {job.id} ({job.recipe_id}) in slot {slot.id}",
        f"steps: {steps}\nshots:\n{shots}\nestimated price: ${idea.content['cost']['total']:.2f}\n\n"
        "Next the Producer makes a character frame for every shot on RunningHub (frames pass an automatic gate), then "
        "a video per shot, cuts the montage like the donor and sends the finished video to the owner: 👍 → the "
        "Distributor makes a post package, 👎 → a reason.",
    )
    assert job.recipe_id == "story_one_donor" and len(job.params["shots"]) == 3
