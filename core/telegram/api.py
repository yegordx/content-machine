"""A thin Telegram Bot API client."""

import io
import json
from pathlib import Path
from typing import Any

import httpx

MAX_CAPTION = 1024
MAX_TEXT = 4096
VIDEO = (".mp4", ".mov", ".webm")


class TelegramError(RuntimeError):
    pass


def jpeg(path: Path, quality: int = 95) -> bytes:
    """A photo for Telegram: it sometimes rejects PNG (IMAGE_PROCESS_FAILED) — JPEG 95 is visually lossless."""
    if path.suffix.lower() in (".jpg", ".jpeg"):
        return path.read_bytes()
    from PIL import Image

    buf = io.BytesIO()
    Image.open(path).convert("RGB").save(buf, "JPEG", quality=quality, subsampling=0)
    return buf.getvalue()


def album_media(paths: list[Path]) -> tuple[list[dict[str, Any]], dict[str, tuple[str, bytes]]]:
    """An album of photos and videos. Attachment names p0.jpg, p1.mp4: dots in a name break the upload."""
    media, files = [], {}
    for i, p in enumerate(paths):
        if p.suffix.lower() in VIDEO:
            media.append({"type": "video", "media": f"attach://p{i}", "supports_streaming": True})
            files[f"p{i}"] = (f"p{i}.mp4", p.read_bytes())
        else:
            media.append({"type": "photo", "media": f"attach://p{i}"})
            files[f"p{i}"] = (f"p{i}.jpg", jpeg(p))
    return media, files


def keyboard(buttons: list[list[dict[str, str]]]) -> dict[str, Any] | None:
    if not buttons:
        return None
    return {"inline_keyboard": [[{"text": b["text"], "callback_data": b["data"]} for b in row] for row in buttons]}


class Bot:
    def __init__(self, token: str, timeout: float = 60) -> None:
        if not token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is not set in .env")
        self.base = f"https://api.telegram.org/bot{token}"
        self.http = httpx.Client(timeout=timeout)

    def call(self, method: str, files: dict[str, Any] | None = None, **params: Any) -> Any:
        data = {k: json.dumps(v) if isinstance(v, dict | list) else v for k, v in params.items() if v is not None}
        r = self.http.post(f"{self.base}/{method}", data=data, files=files)
        body = r.json()
        if not body.get("ok"):
            raise TelegramError(f"{method}: {body.get('description')}")
        return body["result"]

    def send(self, chat_id: int, kind: str, text: str, buttons: list[list[dict[str, str]]], media: list[str]) -> int:
        markup = keyboard(buttons)
        no_preview = {"is_disabled": True}
        if kind == "text":
            res = self.call(
                "sendMessage",
                chat_id=chat_id,
                text=text[:MAX_TEXT],
                reply_markup=markup,
                link_preview_options=no_preview,
            )
        elif kind == "album":
            items, files = album_media([Path(p) for p in media])
            album = self.call("sendMediaGroup", chat_id=chat_id, media=items, files=files)
            # an album cannot have buttons — the text and buttons go as a reply to it
            res = self.call(
                "sendMessage",
                chat_id=chat_id,
                text=text[:MAX_TEXT],
                reply_markup=markup,
                reply_parameters={"message_id": album[0]["message_id"]},
                link_preview_options=no_preview,
            )
        else:
            method, field = ("sendVideo", "video") if kind == "video" else ("sendPhoto", "photo")
            path = Path(media[0])
            with path.open("rb") as f:
                res = self.call(
                    method,
                    files={field: (path.name, f)},
                    chat_id=chat_id,
                    caption=text[:MAX_CAPTION],
                    reply_markup=markup,
                )
        return res["message_id"]

    def edit(
        self, chat_id: int, message_id: int, text: str, buttons: list[list[dict[str, str]]], is_media: bool
    ) -> None:
        markup = keyboard(buttons) or {"inline_keyboard": []}
        if is_media:
            self.call(
                "editMessageCaption",
                chat_id=chat_id,
                message_id=message_id,
                caption=text[:MAX_CAPTION],
                reply_markup=markup,
            )
        else:
            self.call(
                "editMessageText",
                chat_id=chat_id,
                message_id=message_id,
                text=text[:MAX_TEXT],
                reply_markup=markup,
                link_preview_options={"is_disabled": True},
            )

    def updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        self.http.timeout = httpx.Timeout(timeout + 15)
        return self.call("getUpdates", offset=offset, timeout=timeout, allowed_updates=["message", "callback_query"])

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)
