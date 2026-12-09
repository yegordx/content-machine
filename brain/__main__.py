"""Brain: the daily slot plan, repeat ideas (the main path), the dispatcher every 10 minutes.

python -m brain run                          — the brain loop (a service in docker-compose.yml)
python -m brain plan                         — build the slot plan now
python -m brain repeat [n]                   — n repeat ideas now (approved at once; the frame card comes next)
python -m brain ideas [n] [remake,life]      — n story ideas now (experiment; cards to the owner)
python -m brain cancel-ideas <id,id> <why>   — cancel ideas (and their jobs on a step boundary)
"""

import sys
import time
from datetime import datetime

from brain import dispatcher, ideas, plan, repeat
from core import clock, heartbeat, kv, worktime
from core.db import session
from core.knowledge import knowledge


def plan_due(at: datetime) -> bool:
    """The plan once a day at brain.plan.at (owner's time zone); a missed one (machine was off) — right at start."""
    with session() as s:
        last = (kv.get(s, "brain:plan") or {}).get("date")
    today = clock.local(at).date().isoformat()
    at_time = datetime.strptime(knowledge().settings.brain["plan"]["at"], "%H:%M").time()
    return last != today and (clock.local(at).time() >= at_time or last is None)


def plan_now(at: datetime | None = None) -> dict:
    at = at or clock.now()
    with session() as s:
        res = plan.run(s, at)
        kv.put(s, "brain:plan", {"date": clock.local(at).date().isoformat(), "at": at.isoformat(), **res})
    return res


def run() -> None:
    print("Brain: started", flush=True)
    with session() as s:  # machine downtime before the start does not count against deadlines
        worktime.note_start(s, "brain")
    while True:
        heartbeat.beat("brain")
        try:
            now = clock.now()
            if plan_due(now):
                print({"plan": plan_now(now)}, flush=True)
            with session() as s:  # every 10 minutes: reserve, missed slots, decisions, dispatcher
                plan.fill_from_reserve(s, now)
                plan.mark_missed(s, now)
                res = dispatcher.run(s, now)
            with session() as s:  # the main path: a repeat of one library video when the slots need one
                res["repeat"] = repeat.tick(s, now)
                s.commit()
            with session() as s:  # story ideas (experiment, off by default: director.remake.ideas)
                res["ideas"] = ideas.tick(s, now)
            if any(res.values()):
                print(dict(res), flush=True)
        except Exception as e:  # noqa: BLE001 — the loop must not die
            print(f"Brain error: {e!r}", flush=True)
        end = time.monotonic() + 600
        while time.monotonic() < end:
            heartbeat.beat("brain")
            try:
                with session() as s:  # an owner's reply to an idea card — at once, not on the next tick
                    if n := ideas.edits(s):
                        print({"idea_edits": n}, flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"idea edit error: {e!r}", flush=True)
            time.sleep(30)


def make_ideas(n: int, kinds: list[str]) -> None:
    made = 0
    with session() as s:
        for _ in range(n * 3):
            if made >= n:
                break
            kind = kinds[made % len(kinds)]
            if kind == "life":
                idea = ideas.propose_life(s)
                skip = None if idea else kv.get(s, "creative:life_skip")
            else:
                ex = next(iter(ideas.pick(s, 1)), None)
                if ex is None:
                    print("no breakdowns left for ideas")
                    kinds = [k for k in kinds if k != "remake"] or ["life"]
                    continue
                idea = ideas.propose(s, ex)
                skip = None if idea else ex.tech.get("remake_skip")
            s.commit()
            if idea is None:
                print(f"{kind}: refused — {skip}")
                continue
            made += 1
            c = idea.content
            print(f"idea {idea.id} ({kind}): «{c['title']}», donor {c['donor']['url']}, shots {len(c['plan'])}, "
                  f"${c['cost']['total']}")  # fmt: skip


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run":
        run()
    elif cmd == "plan":
        print(plan_now())
    elif cmd == "repeat":
        with session() as s:
            for ex, comp in repeat.pick(s, int(sys.argv[2]) if len(sys.argv) > 2 else 1):
                idea = repeat.propose(s, ex, comp)
                print(f"idea {idea.id}: repeat of @{ex.author} ({ex.url}), compatibility {comp:.2f}")
            s.commit()
    elif cmd == "ideas":
        make_ideas(int(sys.argv[2]) if len(sys.argv) > 2 else 3,
                   (sys.argv[3] if len(sys.argv) > 3 else "remake,life").split(","))  # fmt: skip
    elif cmd == "cancel-ideas" and len(sys.argv) > 3:
        with session() as s:
            ids = [int(x) for x in sys.argv[2].split(",")]
            print("\n".join(ideas.cancel(s, ids, " ".join(sys.argv[3:]))))
    else:
        print(__doc__)
