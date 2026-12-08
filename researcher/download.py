"""Download — step 4 of the funnel: the provider's direct link, otherwise yt-dlp by the post link.

Exemplar files — storage/exemplars/<platform>/<post id>/: video.mp4, cover.jpg, keyframes/.
A deleted, private or logged-in-only video is not a failure but a property of the video: Unusable.
"""

from pathlib import Path
from typing import Any

import httpx
import yt_dlp
from yt_dlp.networking.impersonate import ImpersonateTarget

from core.settings import settings
from researcher.errors import Unusable

UNAVAILABLE = [
    ("Video not available", "video unavailable (deleted or hidden)"),
    ("status code 10231", "video unavailable (deleted or hidden)"),
    ("status code 10204", "video unavailable (deleted or hidden)"),
    ("not comfortable for some audiences", "logged-in only video (18+)"),
    ("Log in for access", "logged-in only video (18+)"),
    ("private", "private video"),
    ("IP address is blocked", "video blocked in our region"),
]
HEADERS = {"User-Agent": "Mozilla/5.0"}


def folder(platform: str, post_id: str) -> Path:
    d = settings().storage_dir / "exemplars" / platform / post_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def ydl(**extra: Any) -> yt_dlp.YoutubeDL:
    # TikTok serves pages only to a "browser": yt-dlp impersonates Chrome via curl_cffi
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "impersonate": ImpersonateTarget.from_str("chrome")}
    return yt_dlp.YoutubeDL({**opts, **extra})


def _direct(url: str, out: Path, platform: str, kind: str) -> bool:
    try:
        r = httpx.get(
            url, timeout=120, follow_redirects=True, headers={**HEADERS, "Referer": f"https://www.{platform}.com/"}
        )
    except httpx.HTTPError:
        return False  # the link expired — try another way
    if r.status_code == 200 and r.headers.get("content-type", "").startswith(kind) and r.content:
        out.write_bytes(r.content)
        return True
    return False


def cover(platform: str, post_id: str, url: str | None) -> Path | None:
    out = folder(platform, post_id) / "cover.jpg"
    if out.exists() and out.stat().st_size > 0:
        return out
    return out if url and _direct(url, out, platform, "image") else None


def video(platform: str, post_id: str, post_url: str, media_url: str | None = None) -> Path:
    out = folder(platform, post_id) / "video.mp4"
    if out.exists() and out.stat().st_size > 0:
        return out
    if media_url and _direct(media_url, out, platform, "video"):
        return out
    try:
        with ydl(outtmpl=str(out.with_suffix(".%(ext)s")), format="bv*+ba/b", merge_output_format="mp4") as y:
            y.download([post_url])
    except yt_dlp.utils.DownloadError as e:
        msg = str(e)
        for pattern, why in UNAVAILABLE:
            if pattern in msg:
                raise Unusable(why) from e
        raise RuntimeError(f"download failed: {msg.splitlines()[-1][:300]}") from e
    if not out.exists():
        found = [p for p in out.parent.glob("video.*") if p.suffix != ".jpg"]
        if not found:
            raise RuntimeError("yt-dlp did not create a file")
        found[0].rename(out)
    return out
