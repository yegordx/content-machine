"""RunningHub: ComfyUI workflows on cloud GPUs (https://www.runninghub.ai).

Flow: upload(file) → server-side name → create(workflow_id, [(node, field, value)]) → status(task) → outputs.
The API only changes field values of existing nodes; links and new nodes are edited on the website. The task price
comes as consumeMoney in the outputs, the wallet balance from balance().

The workflow id is not stored in the repository: a card names an environment variable (`workflow_id_env`) that holds
the id of YOUR workflow on RunningHub. See docs/runninghub.md.
"""

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

from core.settings import settings
from producer.adapters.base import RetryLater

BASE = "https://www.runninghub.ai"


class RunningHubError(RuntimeError):
    pass


class RunningHubBusy(RunningHubError, RetryLater):
    """The RunningHub queue or machines are busy (TASK_QUEUE_MAXED and the like): no task created — retry later."""


BUSY = ("MAXED", "BUSY", "TOO_MANY", "TOO MANY", "RATE_LIMIT", "RATE LIMIT")


def _key() -> str:
    if not settings().runninghub_api_key:
        raise RunningHubError("RUNNINGHUB_API_KEY is not set in .env")
    return settings().runninghub_api_key


def workflow_id(prov: dict[str, Any]) -> str:
    """The workflow id: from the environment variable named by the card, or a literal id in the card."""
    if env := prov.get("workflow_id_env"):
        value = (os.environ.get(env) or str(getattr(settings(), env.lower(), "") or "")).strip()
        if not value:
            raise RunningHubError(f"{env} is not set in .env — put the id of your RunningHub workflow there")
        return value
    return str(prov["workflow_id"])


def _post(path: str, **kw: Any) -> Any:
    r = httpx.post(f"{BASE}{path}", timeout=300, **kw)
    r.raise_for_status()
    body = r.json()
    if body.get("code") != 0:
        why = f"{path}: {body.get('msg')} {str(body.get('data'))[:300]}"
        if any(w in str(body.get("msg") or "").upper() for w in BUSY):
            raise RunningHubBusy(why)
        raise RunningHubError(why)
    return body["data"]


def get_workflow(wid: str) -> dict[str, Any]:
    """The API-format graph of a workflow — handy to look up node ids for a card."""
    data = _post("/api/openapi/getJsonApiFormat", json={"apiKey": _key(), "workflowId": wid})
    return json.loads(data["prompt"])


def upload(path: Path) -> str:
    with path.open("rb") as f:
        return _post(
            "/task/openapi/upload", data={"apiKey": _key(), "fileType": "input"}, files={"file": (path.name, f)}
        )["fileName"]


def create(wid: str, fields: list[tuple[str, str, Any]], instance: str | None = None) -> str:
    """instance="plus" — a 48 GB GPU machine (more expensive), for long videos and high resolution."""
    nodes = [{"nodeId": n, "fieldName": f, "fieldValue": v} for n, f, v in fields]
    body: dict[str, Any] = {"apiKey": _key(), "workflowId": wid, "nodeInfoList": nodes}
    if instance:
        body["instanceType"] = instance
    return _post("/task/openapi/create", json=body)["taskId"]


def wait(task_id: str, timeout: float = 3 * 3600, every: float = 30) -> list[dict[str, Any]]:
    """Blocking wait — for scripts; the engine polls with poll_task instead."""
    start = time.time()
    while time.time() - start < timeout:
        st = status(task_id)
        if st == "SUCCESS":
            return _post("/task/openapi/outputs", json={"apiKey": _key(), "taskId": task_id})
        if st == "FAILED":
            raise RunningHubError(f"task {task_id} failed: {str(outputs_raw(task_id))[:500]}")
        time.sleep(every)
    raise RunningHubError(f"task {task_id} did not finish in {timeout:.0f} s")


def download(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with httpx.stream("GET", url, timeout=600, follow_redirects=True) as r:
        r.raise_for_status()
        with dest.open("wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
    return dest


def balance() -> float:
    """API wallet balance, USD."""
    data = _post("/uc/openapi/accountStatus", json={"apikey": _key()})
    return float(data["remainMoney"])


# ── A task without waiting: submit now, check on later engine ticks ─────────────────────────────────────────


def status(task_id: str) -> str:
    r = httpx.post(f"{BASE}/task/openapi/status", json={"apiKey": _key(), "taskId": task_id}, timeout=60)
    return str(r.json().get("data"))


def outputs_raw(task_id: str) -> dict[str, Any]:
    r = httpx.post(f"{BASE}/task/openapi/outputs", json={"apiKey": _key(), "taskId": task_id}, timeout=60)
    return r.json()


MEDIA = (".mp4", ".webm", ".mov", ".png", ".jpg", ".jpeg", ".webp")


def pick(outs: list[dict[str, Any]], prefix: str | None) -> str | None:
    """The result file: by the file name prefix of the save node (card), otherwise the only media file."""
    media = [o for o in outs if o.get("fileUrl", "").split("?")[0].lower().endswith(MEDIA)]
    if prefix:
        named = [o for o in media if prefix in (o.get("objectKey") or o["fileUrl"])]
        if named:
            return named[0]["fileUrl"]
    return media[0]["fileUrl"] if len(media) == 1 else None


def submit_task(card: dict[str, Any], inputs: dict[str, Any]) -> str:
    import tempfile

    from producer.adapters.base import fields, file_inputs, prepared

    inputs = prepared(card, inputs, Path(tempfile.mkdtemp(prefix="rh_")))
    up = {  # only real files are uploaded (frame, video); traits and prompt additions go as text into node fields
        k: upload(Path(inputs[k]))
        for k in file_inputs(card)
        if isinstance(inputs.get(k), str) and len(inputs[k]) < 400 and Path(inputs[k]).is_file()
    }
    prov = card["provider"]
    return create(workflow_id(prov), fields(card, inputs, up), instance=prov.get("instance"))


def poll_task(card: dict[str, Any], task_id: str, out_dir: Path):
    """None — still running. Done — a Result with the file, the price (consumeMoney) and the time (taskCostTime)."""
    from producer.adapters.base import AdapterError, Result

    st = status(task_id)
    if st not in ("SUCCESS", "FAILED"):
        return None
    body = outputs_raw(task_id)
    if st == "FAILED":
        reason = (body.get("data") or {}).get("failedReason") if isinstance(body.get("data"), dict) else body.get("msg")
        raise AdapterError(f"RunningHub: task failed: {json.dumps(reason, ensure_ascii=False)[:400]}")
    outs = body.get("data") or []
    url = pick(outs, card["provider"].get("output_prefix"))
    if not url:
        raise AdapterError("RunningHub returned no result")
    name = url.split("?")[0].rsplit("/", 1)[-1]
    path = download(url, out_dir / name)
    usd = max((float(o.get("consumeMoney") or 0) for o in outs), default=0.0)
    secs = max((float(o.get("taskCostTime") or 0) for o in outs), default=0.0)
    return Result(files=[path], usd=usd, seconds=secs, meta={"task_id": task_id})
