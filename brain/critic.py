"""Script critic: answers yes/no to 8 questions with a short reason and never rewrites the script.

The code decides: all "yes" — the script passes; otherwise the scriptwriter gets one retry with the list of reasons
(brain/ideas.py). A critic that is allowed to "fix" scripts turns into a second scriptwriter and rejects nothing.
"""

import json
from typing import Any

from sqlalchemy.orm import Session

from brain import script
from core import costs, gemini
from core.knowledge import knowledge

MODULE = "brain"
QUESTIONS = (
    "one_world",
    "outfit_holds",
    "clear_without_text",
    "state_is_visible",
    "first_second",
    "one_idea_of_appeal",
    "producible",
    "safe",
)
ANSWER = {
    "type": "OBJECT",
    "properties": {"ok": {"type": "BOOLEAN"}, "why": {"type": "STRING"}},
    "required": ["ok", "why"],
}
SCHEMA = {"type": "OBJECT", "properties": dict.fromkeys(QUESTIONS, ANSWER), "required": list(QUESTIONS)}


def donor_text(sc: dict[str, Any]) -> str:
    lines = []
    for i, p in enumerate(sc.get("donor_plans") or [], 1):
        lines.append(f"{i}. {p.get('seconds')} s — {p.get('action')} ({p.get('place')}, {p.get('framing')} shot)")
    return "\n".join(lines) or "unknown"


def review(s: Session, sc: dict[str, Any]) -> dict[str, Any]:
    """{ok, answers, issues}. ok — all 8 answers are "yes". If Gemini fails, the script passes with a note: the critic
    never drops an idea, the owner still sees the card before any spend."""
    from brain.ideas import character

    k = knowledge()
    ch = character(s)
    keep = {key: sc.get(key) for key in script.SCHEMA["properties"] if key != "donor"}
    body = k.prompt("script_critic").format(
        character=script.character_text(ch), donor=donor_text(sc), script=json.dumps(keep, ensure_ascii=False)
    )
    try:
        data, usd, _ = gemini.json_call(MODULE, k.settings.brain["ideas"]["model"], [{"text": body}], SCHEMA, 0.2)
    except Exception:  # noqa: BLE001
        return {"ok": True, "answers": {}, "issues": ["the critic did not answer — script not checked"]}
    costs.record(s, MODULE, "gemini", usd, 1, "calls", meta={"stage": "script_critic"})
    answers = {q: {"ok": bool((data.get(q) or {}).get("ok")), "why": str((data.get(q) or {}).get("why") or "")}
               for q in QUESTIONS}  # fmt: skip
    issues = [f"{q}: {a['why']}" for q, a in answers.items() if not a["ok"]]
    return {"ok": not issues, "answers": answers, "issues": issues, "usd": round(usd, 5)}
