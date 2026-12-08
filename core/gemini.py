"""Gemini calls for the modules: a JSON answer by schema, an image (Nano Banana), the price in USD.

The key depends on the module (core.settings.gemini_key): the Researcher may have its own, the others share one.
Prices are in knowledge/settings.yaml, gemini.prices (an estimate — check ai.google.dev/pricing).
"""

import base64
import io
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from core.knowledge import knowledge
from core.settings import gemini_key

API = "https://generativelanguage.googleapis.com/v1beta/models"
# A Google filter refusal is a property of the request, not a failure: retrying is useless
BLOCKED = {
    "PROHIBITED_CONTENT",
    "SAFETY",
    "BLOCKLIST",
    "OTHER",
    "IMAGE_SAFETY",
    "IMAGE_OTHER",
    "IMAGE_PROHIBITED_CONTENT",
    "IMAGE_RECITATION",
    "RECITATION",
    "NO_IMAGE",
}
RETRY_CODES = {429, 500, 502, 503, 504}
EXHAUSTED = ("billing", "prepay", "credit", "exceeded your current quota", "quota exceeded")
TRANSIENT = ("high demand", "overloaded", "unavailable", "try again later", "deadline exceeded", "internal error")


class Exhausted(RuntimeError):
    """Money or key quota ran out: pause the Gemini work, do not fail tasks."""


class Refused(RuntimeError):
    """Gemini refused to answer (content filter)."""


def price(model: str) -> tuple[float, float]:
    """(input, output) in $ per 1M tokens."""
    prices = knowledge().settings.gemini["prices"]
    return tuple(prices.get(model, prices["default"]))


def image_part(src: Path | bytes, max_side: int | None = None, quality: int = 90) -> dict[str, Any]:
    """A picture for a request. max_side — downscale (fewer tokens)."""
    data = src.read_bytes() if isinstance(src, Path) else src
    mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
    if max_side:
        from PIL import Image

        img = Image.open(io.BytesIO(data))
        if max(img.size) > max_side:
            img.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=quality)
            data, mime = buf.getvalue(), "image/jpeg"
    return {"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}}


def video_part(path: Path) -> dict[str, Any]:
    return {"inline_data": {"mime_type": "video/mp4", "data": base64.b64encode(path.read_bytes()).decode()}}


def transient(e: Exception) -> bool:
    """A temporary error (overload, 429/5xx): do not break the work, retry later."""
    t = str(e).lower()
    return "gemini" in t and (
        bool(re.search(r"gemini[^:]{0,60}\b(429|500|502|503|504)\b", t)) or any(w in t for w in TRANSIENT)
    )


def call(
    module: str,
    model: str,
    parts: list[dict[str, Any]],
    config: dict[str, Any],
    timeout: float = 300,
    retries: int = 3,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """One generateContent request with retries on overload."""
    body = {"contents": [{"parts": parts}], "generationConfig": config}
    with httpx.Client(timeout=timeout, transport=transport) as http:
        for attempt in range(retries):
            r = http.post(f"{API}/{model}:generateContent", headers={"x-goog-api-key": gemini_key(module)}, json=body)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 402, 403, 429) and any(w in r.text.lower() for w in EXHAUSTED):
                raise Exhausted(f"Gemini {model} {r.status_code}: {r.text[:300]}")
            if r.status_code not in RETRY_CODES or attempt == retries - 1:
                raise RuntimeError(f"Gemini {model} {r.status_code}: {r.text[:300]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("unreachable")


def _parts(data: dict[str, Any]) -> list[dict[str, Any]]:
    cand = (data.get("candidates") or [{}])[0]
    parts = cand.get("content", {}).get("parts") or []
    if not parts:
        reason = (data.get("promptFeedback") or {}).get("blockReason") or cand.get("finishReason")
        if reason in BLOCKED:
            raise Refused(f"Gemini refused ({reason}) {cand.get('finishMessage', '')[:200]}")
        raise RuntimeError(f"Gemini returned no answer: {str(data)[:300]}")
    return parts


def usd(data: dict[str, Any], model: str) -> float:
    """Price of an answer by tokens; "thinking" is billed as output."""
    u = data.get("usageMetadata", {})
    t_out = u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)
    p_in, p_out = price(model)
    return (u.get("promptTokenCount", 0) * p_in + t_out * p_out) / 1_000_000


def json_call(
    module: str,
    model: str,
    parts: list[dict[str, Any]],
    schema: dict[str, Any],
    temperature: float = 0.2,
    thinking: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> tuple[Any, float, dict[str, Any]]:
    """An answer strictly by schema. Returns (data, price USD, tokens)."""
    config: dict[str, Any] = {
        "responseMimeType": "application/json",
        "responseSchema": schema,
        "temperature": temperature,
    }
    if thinking is not None:
        config["thinkingConfig"] = {"thinkingBudget": thinking}
    data = call(module, model, parts, config, transport=transport)
    cost = usd(data, model)
    text = "".join(p.get("text", "") for p in _parts(data) if not p.get("thought"))
    if not text:
        raise RuntimeError("Gemini returned empty text")
    return json.loads(text), cost, data.get("usageMetadata", {})


def image_call(
    module: str, model: str, parts: list[dict[str, Any]], aspect: str = "4:5", size: str | None = None
) -> bytes:
    """One Gemini Image (Nano Banana) picture from references and text."""
    image_config: dict[str, Any] = {"aspectRatio": aspect}
    if size:
        image_config["imageSize"] = size
    data = call(module, model, parts, {"responseModalities": ["IMAGE"], "imageConfig": image_config})
    for part in _parts(data):
        raw = (part.get("inlineData") or part.get("inline_data") or {}).get("data")
        if raw:
            return base64.b64decode(raw)
    cand = (data.get("candidates") or [{}])[0]
    raise Refused(f"no image: {cand.get('finishReason')} {cand.get('finishMessage', '')[:200]}")
