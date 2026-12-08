"""Statuses and allowed transitions of entities.

One source of truth: the CHECK constraints in the database (core.models) and the status helper (core.status) are
built from it. The initial status is set on create; a transition outside the table is an error.
"""

Transitions = dict[str, set[str]]


def _chain(*states: str) -> Transitions:
    """a → b → c: each one to the next."""
    out: Transitions = {s: set() for s in states}
    for a, b in zip(states, states[1:], strict=False):
        out[a].add(b)
    return out


def _merge(*parts: Transitions) -> Transitions:
    out: Transitions = {}
    for p in parts:
        for k, v in p.items():
            out.setdefault(k, set()).update(v)
    return out


TRANSITIONS: dict[str, Transitions] = {
    # Characters and channels
    "characters": _merge(
        _chain("intake", "dataset", "training", "active"),
        {"active": {"paused", "archived"}, "paused": {"active", "archived"}, "archived": set()},
    ),
    "story_facts": {"active": {"retired"}, "retired": set()},
    "story_arcs": _chain("planned", "active", "done"),
    "story_events": {"planned": {"active", "skipped"}, "active": {"used", "skipped"}, "used": set(), "skipped": set()},
    "datasets": {
        "generating": {"review"},
        "review": {"regenerating", "approved", "rejected"},
        "regenerating": {"review"},
        "approved": set(),
        "rejected": set(),
    },
    "loras": {"queued": {"training", "failed"}, "training": {"ready", "failed"}, "ready": set(), "failed": set()},
    "accounts": {
        "planned": {"warming", "active", "closed"},
        "warming": {"active", "closed"},
        "active": {"paused", "closed"},
        "paused": {"active", "closed"},
        "closed": set(),
    },
    # Researcher
    "competitors": {"proposed": {"confirmed", "dismissed"}, "confirmed": {"dismissed"}, "dismissed": {"confirmed"}},
    "research_requests": {
        "new": {"active", "cancelled"},
        "active": {"done", "cancelled"},
        "done": set(),
        "cancelled": set(),
    },
    "exemplars": {
        "found": {"queued", "rejected", "signal"},
        "queued": {"downloaded", "skipped", "rejected"},  # rejected — the video was deleted before download
        "downloaded": {"analyzed", "rejected", "signal"},
        "analyzed": {"in_library", "rejected", "signal"},
        "in_library": {"archived"},
        "archived": set(),
        "signal": {"queued"},  # owner's link: analyze a viral or long video anyway
        "skipped": {"queued"},  # owner's link to a video that was not downloaded in time
        "rejected": {"analyzed"},  # re-check after a prompt change
    },
    # A trend changes state by snapshots in any direction: revives, becomes evergreen, dies.
    "trends": {
        s: {"emerging", "rising", "peak", "fading", "dead", "evergreen"} - {s}
        for s in ("emerging", "rising", "peak", "fading", "dead", "evergreen")
    },
    # Format: candidate → trial → main → retired; a retired one revives as a trial on new spikes.
    "formats": {
        "candidate": {"trial", "main", "retired"},  # main — only a starting format marked so in knowledge
        "trial": {"main", "retired"},
        "main": {"retired"},
        "retired": {"trial"},
    },
    # Shot: cut → described → ready; an unfit one with a reason; a ready one is archived after the retention period.
    "shots": {
        "new": {"described", "unusable"},
        "described": {"ready", "unusable"},
        "ready": {"archived", "unusable"},
        "unusable": set(),
        "archived": set(),
    },
    # Brain
    "ideas": {
        "draft": {"proposed", "cancelled"},
        "proposed": {"approved", "rejected", "expired", "cancelled"},
        "approved": {"cancelled"},
        "rejected": set(),
        "expired": set(),
        "cancelled": set(),
    },
    "plan_slots": {
        "open": {"assigned", "missed", "cancelled"},  # missed from open — the slot was never filled
        "assigned": {"open", "missed", "cancelled"},
        "missed": set(),
        "cancelled": set(),
    },
    # Producer
    "jobs": {
        "queued": {"running", "failed", "cancelled"},
        "running": {"waiting_owner", "done", "failed", "cancelled"},
        "waiting_owner": {"running", "failed", "cancelled"},
        "done": set(),
        "failed": {"queued"},  # retry from the failed step on the owner's word (producer retry)
        "cancelled": set(),
    },
    "job_steps": {
        "pending": {"running", "failed", "cancelled"},  # failed — submit failed, no task was created
        "running": {"done", "failed", "pending"},
        "waiting": {"approved", "rejected", "cancelled"},
        "done": set(),
        "failed": set(),
        "approved": set(),
        "rejected": set(),
        "cancelled": set(),
    },
    "assets": {
        "new": {"ok", "bad", "review"},
        "ok": set(),
        "bad": set(),
        "review": {"approved", "rejected"},
        "approved": {"archived"},
        "rejected": {"archived"},
        "archived": set(),
    },
    # Distributor
    "publications": {
        "ready": {"notified", "skipped"},
        "notified": {"posted", "skipped", "expired"},
        "expired": {"posted"},
        "posted": set(),
        "skipped": set(),
    },
}

# The status field, if it is not called status.
FIELD = {"trends": "state"}


def states(table: str) -> list[str]:
    return sorted(TRANSITIONS[table])


def allowed(table: str, old: str, new: str) -> bool:
    return new in TRANSITIONS[table].get(old, set())
