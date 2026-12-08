"""Core commands: bring the database up to date and check the machine.

python -m core init                 — migrations, knowledge into the database, starting formats, character cards
python -m core check                — validate knowledge/ without touching the database
python -m core status               — heartbeat of every part, queues, today's spending
python -m core alive <part> <min>   — exit 0 if the part checked in within <min> minutes (docker healthcheck)
"""

import subprocess
import sys

from core.settings import ROOT

PARTS = ("panel", "researcher", "researcher-analyze", "brain", "producer", "distributor", "analytics")


def init() -> None:
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True)
    from core.db import session
    from core.knowledge import load, sync, sync_formats
    from studio.migrate import sync_characters

    with session() as s:
        k = load()
        res = sync(s, k)
        fmt = sync_formats(s, k)
        chars = sync_characters(s)
    print(f"knowledge: {res['total']} files, {res['new']} new versions")
    print(f"formats: {fmt['total']} ({fmt['new']} new, {fmt['promoted']} in work)")
    print(f"characters: {chars['total']} ({chars['changed']} changed)")
    for w in k.warnings:
        print(f"warning: {w}")


def check() -> None:
    from core.knowledge import KnowledgeError, load

    try:
        k = load()
    except KnowledgeError as e:
        print(e)
        sys.exit(1)
    for w in k.warnings:
        print(f"warning: {w}")
    print("knowledge is valid")


def status() -> None:
    from sqlalchemy import func, select

    from core import costs, heartbeat
    from core.db import session
    from core.models import Exemplar, Idea, Job

    with session() as s:
        for p in PARTS:
            a = heartbeat.age(s, p)
            print(f"  {p:20} {'never' if a is None else f'{a:.0f} s ago'}")
        for name, model in (("library", Exemplar), ("ideas", Idea), ("jobs", Job)):
            rows = s.execute(select(model.status, func.count()).group_by(model.status)).all()
            print(f"{name}: " + (", ".join(f"{k} {v}" for k, v in rows) or "empty"))
        print(f"spent today: ${float(costs.spent_today(s)):.2f}")


def alive(part: str, minutes: float) -> None:
    from core import heartbeat
    from core.db import session

    try:
        with session() as s:
            a = heartbeat.age(s, part)
    except Exception:  # noqa: BLE001 — no database: not healthy
        sys.exit(1)
    sys.exit(0 if a is not None and a < minutes * 60 else 1)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "init":
        init()
    elif cmd == "check":
        check()
    elif cmd == "alive":
        alive(sys.argv[2], float(sys.argv[3]))
    else:
        status()
