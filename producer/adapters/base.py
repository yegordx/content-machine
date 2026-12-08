"""Shared adapter code: the task result and the run fields built from a generator card.

A card says which field of which workflow node gets which value (`fields`): a job input (`from: input.video`), a card
parameter (`from: param.seed`), a computed value (`from: calc.height`) or a constant `value`.
"""

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class AdapterError(RuntimeError):
    """The provider task did not work — the step fails with this reason."""


class RetryLater(AdapterError):
    """A transient failure: overload, gateway, the provider queue is full, a provider-side failure without a charge.
    The task was not created or died unpaid — the step retries by itself later, up to producer.retry_later.max times.
    Any other AdapterError is "broken" (bad data, filter refusal, no money): the step fails at once."""


def transient(e: BaseException, paid_submit: bool = False) -> bool:
    """A "retry later" failure, not a "broken" one. paid_submit — a failure while submitting a paid task: then only
    errors after which the task was surely not created (the request never left, the provider said "busy"), otherwise
    a retry could pay twice. Polling and free local steps are safe to retry on any network error."""
    import httpx

    if isinstance(e, RetryLater):
        return True
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        return code in (429, 502, 503) if paid_submit else code in (408, 429) or code >= 500
    if isinstance(e, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout | ConnectionRefusedError):
        return True  # no connection — the request never left
    return not paid_submit and isinstance(e, httpx.TransportError | TimeoutError | ConnectionError)


@dataclass
class Result:
    files: list[Path]
    usd: float = 0.0
    seconds: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def video_size(path: Path) -> tuple[int, int]:
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json",
           str(path)]  # fmt: skip
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    st = json.loads(out)["streams"][0]
    return int(st["width"]), int(st["height"])


def calc(name: str, params: dict[str, Any], inputs: dict[str, Path]) -> Any:
    """Computed field values. height — the height for params.width keeping the video aspect, a multiple of 16."""
    if name == "height":
        w, h = video_size(inputs["video"])
        width = int(params["width"])
        return round(width * h / w / 16) * 16
    raise AdapterError(f"unknown computed field calc.{name}")


def fields(
    card: dict[str, Any], inputs: dict[str, Any], uploaded: dict[str, Any] | None = None
) -> list[tuple[str, str, Any]]:
    """[(node, field, value)] from the card's field map. uploaded — provider-side names of uploaded inputs."""
    params = card.get("params", {})
    up = uploaded or {}
    out = []
    for f in card.get("fields", []):
        src = f.get("from")
        if src is None:
            value = f["value"]
        elif src.startswith("input."):
            key = src.split(".", 1)[1]
            value = up.get(key, inputs.get(key))
            if value is None:
                raise AdapterError(f"the job has no input {key}")
        elif src.startswith("param."):
            value = params[src.split(".", 1)[1]]
        elif src.startswith("calc."):
            value = calc(src.split(".", 1)[1], params, inputs)
        else:
            raise AdapterError(f"unknown field source: {src}")
        out.append((str(f["node"]), f["field"], value))
    return out


def file_inputs(card: dict[str, Any]) -> list[str]:
    """Which job inputs are files that must be uploaded to the provider."""
    return sorted(
        {f["from"].split(".", 1)[1] for f in card.get("fields", []) if str(f.get("from", "")).startswith("input.")}
    )


def prepared(card: dict[str, Any], inputs: dict[str, Any], tmp: Path) -> dict[str, Any]:
    """The frame is scaled down to params.frame_width (a multiple of 16) when the workflow takes its size from it."""
    width = card.get("params", {}).get("frame_width")
    if not width or "frame" not in inputs:
        return inputs
    from PIL import Image

    img = Image.open(inputs["frame"])
    w = int(width) // 16 * 16
    h = round(img.height * w / img.width / 16) * 16
    tmp.mkdir(parents=True, exist_ok=True)
    out = tmp / f"frame_{w}x{h}.png"
    img.convert("RGB").resize((w, h), Image.LANCZOS).save(out)
    return {**inputs, "frame": str(out)}
