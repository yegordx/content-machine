"""Researcher: collection, analysis, the library, trends.

python -m researcher run       — the collection loop (a service in docker-compose.yml)
python -m researcher analyze   — the analysis loop: queue, download, local analysis, Gemini (also a service)
python -m researcher seed      — starting radar phrases into sources (researcher/seed.yaml)
python -m researcher once      — one check of the nearest source (a live check)
python -m researcher report    — today's funnel
python -m researcher check-cuts [apply] [id,id] — cuts inside ready shots (local, free); apply — remove them
                                 from donors
python -m researcher redescribe [n|id,id] — describe ready shots again by the current schema (Gemini; the daily
                                 Gemini limit applies)
"""

import sys
import time
from datetime import timedelta

from sqlalchemy import func, select

from core import clock, heartbeat
from core.db import session
from core.knowledge import knowledge
from core.models import Source
from core.settings import ROOT
from researcher import collect, report
from researcher.sources.scrapecreators import ScrapeCreators

IDLE_MAX_S = 30 * 60  # empty collection — a pause of up to 30 minutes


def tick(client: ScrapeCreators) -> dict | None:
    with session() as s:
        src = collect.next_source(s)
        if src is None:
            return None
        res = collect.run_source(s, client, src)
        return {"source": f"{src.kind}:{src.value}", **res}


def idle_seconds() -> float:
    with session() as s:
        nxt = s.scalar(select(func.min(Source.next_check_at)).where(Source.enabled.is_(True)))
    if nxt is None:
        return IDLE_MAX_S
    return min(max((nxt - clock.now()).total_seconds(), 60), IDLE_MAX_S)


def run() -> None:
    client = ScrapeCreators()
    pause = knowledge().settings.researcher.scrapecreators["min_interval_s"]
    print("Researcher: collection started", flush=True)
    while True:
        heartbeat.beat("researcher")
        try:
            res = tick(client)
        except Exception as e:  # noqa: BLE001 — the loop must not crash; the error shows in the part's log
            print(f"collection error: {e!r}", flush=True)
            res, pause_s = None, 60
        else:
            pause_s = pause if res else idle_seconds()
        if res:
            print(res, flush=True)
        end = time.monotonic() + pause_s
        while time.monotonic() < end:  # heartbeat during the pause too
            heartbeat.beat("researcher")
            time.sleep(min(30, max(end - time.monotonic(), 0)))


def analyze_loop() -> None:
    """Library analysis: covers, download, local analysis, meaning. A longer pause when there is no work."""
    from researcher import worker

    print("Researcher: analysis started", flush=True)
    while True:
        heartbeat.beat("researcher-analyze")
        try:
            out = worker.cycle()
        except Exception as e:  # noqa: BLE001 — the loop must not crash
            print(f"analysis error: {e!r}", flush=True)
            out = {}
        busy = any(v for k, v in out.items() if k != "skipped")
        if busy:
            print(dict(out), flush=True)
        end = time.monotonic() + (15 if busy else 120)
        while time.monotonic() < end:
            heartbeat.beat("researcher-analyze")
            time.sleep(min(30, max(end - time.monotonic(), 0)))


def main(cmd: str) -> None:
    if cmd == "run":
        run()
    elif cmd == "analyze":
        analyze_loop()
    elif cmd == "seed":
        import yaml

        cfg = yaml.safe_load((ROOT / "researcher" / "seed.yaml").read_text(encoding="utf-8"))
        with session() as s:
            print(f"new TikTok radar phrases: {collect.seed(s, cfg['radar'])}")
            print(f"new Instagram radar phrases: {collect.seed(s, cfg.get('instagram_radar') or [], 'instagram')}")
    elif cmd == "once":
        print(tick(ScrapeCreators()) or "nothing to check: no source is due or the daily budget is spent")
    elif cmd == "report":
        with session() as s:
            print(report.funnel_text(s))
    elif cmd == "check-cuts":
        from researcher import shots

        args = sys.argv[2:]
        apply = "apply" in args
        ids = [int(x) for a in args if a != "apply" for x in a.split(",")]
        with session() as s:
            res = shots.check_cuts(s, apply, ids or None)
        for x in res["shots"]:
            print(f"shot {x['shot']} (video {x['exemplar']}): jumps {x['jumps']}, shot changes {x['cuts']}")
        print(
            f"checked {res['checked']}, no file {res['missing']}, with a cut {res['with_cut']}"
            + (" — removed from donors" if apply else " — nothing changed (apply — remove)")
        )
    elif cmd == "redescribe":
        from researcher import shots

        arg = sys.argv[2] if len(sys.argv) > 2 else ""
        ids = [int(x) for x in arg.split(",")] if "," in arg else None
        limit = int(arg) if arg.isdigit() else None
        with session() as s:
            left = len(shots.stale(s))
            res = shots.redescribe(s, ids, limit)
            rest = len(shots.stale(s))
        print(f"old ones {left}: ready {res['ready']}, became unfit {res['unusable']}, skipped {res['skipped']}"
              + (", hit the daily Gemini limit" if res["limit"] else "") + f"; left {rest}")  # fmt: skip
    else:
        print(__doc__)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    _ = timedelta
    main(sys.argv[1] if len(sys.argv) > 1 else "")
