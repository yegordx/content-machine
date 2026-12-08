"""Distributor: package folders, notices and reminders, finding the posted post.

python -m distributor run    — the loop (a service in docker-compose.yml)
python -m distributor tick   — one tick now
python -m distributor package-job <job> ["caption"] [tag,tag]
                             — a package of a finished approved video: a scheduled post in the audience's evening
"""

import sys
import time
from pathlib import Path

from core import heartbeat
from core.db import session
from distributor import worker


def tick() -> dict:
    with session() as s:
        return {k: v for k, v in worker.tick(s).items() if v}


def run() -> None:
    print("Distributor: started", flush=True)
    while True:
        heartbeat.beat("distributor")
        try:
            if out := tick():
                print(out, flush=True)
        except Exception as e:  # noqa: BLE001 — the loop must not crash
            print(f"Distributor error: {e!r}", flush=True)
        for _ in range(2):  # a tick once a minute, the heartbeat every 30 s
            heartbeat.beat("distributor")
            time.sleep(30)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run":
        run()
    elif cmd == "tick":
        print(tick())
    elif cmd == "package-job" and len(sys.argv) > 2:
        caption = sys.argv[3] if len(sys.argv) > 3 else ""
        tags = [t for t in (sys.argv[4] if len(sys.argv) > 4 else "").split(",") if t]
        with session() as s:
            pub = worker.package_job(s, int(sys.argv[2]), caption=caption, hashtags=tags)
            print(f"package: {pub.package_path}")
            print((Path(pub.package_path) / "post.txt").read_text(encoding="utf-8"))
    else:
        print(__doc__)
