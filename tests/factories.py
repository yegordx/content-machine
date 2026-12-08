"""Minimal records for tests: a client, a character, a job with a step."""

from sqlalchemy.orm import Session

from core.models import Character, Client, Job, JobStep


def character(s: Session, slug: str = "test_char") -> Character:
    if c := s.get(Character, slug):
        return c
    client = Client(name="owner", kind="owner")
    s.add(client)
    s.flush()
    c = Character(id=slug, client_id=client.id, name=slug.title(), status="active")
    s.add(c)
    s.flush()
    return c


def job_with_step(s: Session, *, step: str = "video", status: str = "running") -> tuple[Job, JobStep]:
    c = character(s)
    job = Job(character_id=c.id, recipe_id="video_by_example", recipe_version="test", status="running")
    s.add(job)
    s.flush()
    st = JobStep(job_id=job.id, n=1, step=step, kind="generator", tool="wan_soft", status=status, inputs={"frame": 1})
    s.add(st)
    s.flush()
    return job, st
