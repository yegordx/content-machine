"""Producer: the job engine — character frames, shot videos, montage, owner gates.

python -m producer run                 — the Producer loop (a service in docker-compose.yml)
python -m producer retry <job>         — retry a failed job from the failed step
python -m producer cancel <a-b|a,b> <why> — cancel jobs and their shots on a step boundary
python -m producer release-cards       — send the cards that wait for the owner's hours now
"""

import sys
import time

from core import heartbeat, worktime
from core.db import session
from producer import engine


def run() -> None:
    print("Producer: started", flush=True)
    with session() as s:  # machine downtime before the start does not count against gate deadlines
        worktime.note_start(s, "producer")
    while True:
        heartbeat.beat("producer")
        try:
            res = engine.tick()
            if any(res.values()):
                print(dict(res), flush=True)
        except Exception as e:  # noqa: BLE001 — the loop must not die
            print(f"Producer error: {e!r}", flush=True)
        for _ in range(2):  # a tick per minute, a heartbeat every 30 s
            heartbeat.beat("producer")
            time.sleep(30)


def _ids(arg: str) -> list[int]:
    a, _, b = arg.partition("-")
    return list(range(int(a), int(b) + 1)) if b else [int(x) for x in a.split(",")]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run":
        run()
    elif cmd == "retry" and len(sys.argv) > 2:
        with session() as s:
            print(engine.retry(s, int(sys.argv[2])))
    elif cmd == "cancel" and len(sys.argv) > 3:
        with session() as s:
            print("\n".join(engine.cancel(s, _ids(sys.argv[2]), " ".join(sys.argv[3:]))))
    elif cmd == "release-cards":
        from core.telegram import outbox

        with session() as s:
            print(f"cards released now: {outbox.release(s)}")
    else:
        print(__doc__)
