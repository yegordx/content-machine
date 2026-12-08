"""Analytics: measurements of our posts and account on a schedule.

python -m analytics run    — the loop (a service in docker-compose.yml)
python -m analytics tick   — one tick now
"""

import sys
import time

from analytics import worker
from core import heartbeat
from core.db import session


def tick() -> dict:
    with session() as s:
        return dict(worker.tick(s))


def run() -> None:
    print("Analytics: started", flush=True)
    while True:
        heartbeat.beat("analytics")
        try:
            if out := tick():
                print(out, flush=True)
        except Exception as e:  # noqa: BLE001 — the loop must not crash
            print(f"Analytics error: {e!r}", flush=True)
        for _ in range(2):  # a tick once a minute, the heartbeat every 30 s
            heartbeat.beat("analytics")
            time.sleep(30)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run":
        run()
    elif cmd == "tick":
        print(tick())
    else:
        print(__doc__)
