"""Core commands: bring the database up to date and check the machine.

python -m core init                 — migrations, knowledge into the database, starting formats, character cards
python -m core check                — validate knowledge/ and show which keys in .env are set (never their values)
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


# .env line → what stops working without it (docs/keys.md has where to get each one)
KEYS = (
    ("telegram_bot_token", "TELEGRAM_BOT_TOKEN", "no Telegram panel: no cards, no 👍"),
    ("gemini_api_key", "GEMINI_API_KEY", "no video analysis, no frame prep"),
    ("scrapecreators_api_key", "SCRAPECREATORS_API_KEY", "no collection: only your own links"),
    ("runninghub_api_key", "RUNNINGHUB_API_KEY", "no generation"),
    ("runninghub_krea_workflow_id", "RUNNINGHUB_KREA_WORKFLOW_ID", "no character frames"),
    ("runninghub_wan_workflow_id", "RUNNINGHUB_WAN_WORKFLOW_ID", "no videos"),
)


def keys() -> list[str]:
    """One line per key: set or missing and what that means. Values are never printed."""
    from core.settings import settings

    s = settings()
    return [f"  {name:28} {'set' if getattr(s, attr) else 'missing — ' + without}" for attr, name, without in KEYS]


def check() -> None:
    from core.knowledge import KnowledgeError, load
    from core.settings import settings

    try:
        k = load()
    except KnowledgeError as e:
        print(e)
        sys.exit(1)
    for w in k.warnings:
        print(f"warning: {w}")
    print("knowledge is valid")
    print(".env keys (docs/keys.md):")
    for line in keys():
        print(line)
    from studio.migrate import load_seed

    try:
        load_seed(settings().character_id)
    except LookupError:
        print(f"warning: CHARACTER_ID={settings().character_id} — no Characters/*/card.md with this id")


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
