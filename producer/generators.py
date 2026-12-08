"""Generator choice and its adapter. A generator is a tool card in knowledge/tools ("tool:<id>"). A job remembers
which card and which card version made it."""

from pathlib import Path
from typing import Any

from core.knowledge import knowledge
from producer.adapters import gemini_api, runninghub

ADAPTERS = {"runninghub": runninghub, "api:gemini": gemini_api}


def card(source: str) -> tuple[dict[str, Any], str]:
    """(card as a dict, version)."""
    kind, _, ident = source.partition(":")
    if kind == "tool":
        k = knowledge()
        return k.tools[ident].model_dump(), k.version(f"tools/{ident}.yaml")
    raise ValueError(f"unknown generator source: {source}")


def default_source(capability: str) -> str:
    gens = knowledge().generators(capability)
    if not gens:
        raise LookupError(f"no active generator for capability {capability}")
    return f"tool:{gens[0].id}"


def adapter(c: dict[str, Any]):
    kind = c["provider"]["kind"]
    if kind == "api":
        kind = f"api:{c['provider'].get('service')}"
    if kind not in ADAPTERS:
        raise LookupError(f"no adapter for provider {kind}")
    return ADAPTERS[kind]


def paid(c: dict[str, Any]) -> bool:
    return True  # every supported provider is a paid cloud service


def balance(c: dict[str, Any]) -> float | None:
    """Provider balance, USD; None — the provider does not report one (Gemini)."""
    fn = getattr(adapter(c), "balance", None)
    return float(fn()) if fn else None


def out_dir(character: str, job_id: int, step_n: int) -> Path:
    from core import clock
    from core.settings import settings

    d = settings().storage_dir / "assets" / character / clock.local(clock.now()).date().isoformat() / str(job_id)
    d = d / f"step{step_n}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def service(c: dict[str, Any]) -> str:
    """Service name for the cost log: runninghub, gemini …"""
    return c["provider"].get("service") or c["provider"]["kind"]
