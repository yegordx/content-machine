"""ScrapeCreators — the main collection provider: TikTok and Instagram with one key, 1 credit per request, credits are
charged only for a successful answer. Public data only, no login. API docs: https://docs.scrapecreators.com
"""

import re
from datetime import UTC, datetime
from typing import Any

import httpx

from core.settings import settings
from researcher.sources.base import Candidate, Page

API = "https://api.scrapecreators.com"
# (platform, kind) → (path, parameter, list key in the answer, cursor parameter)
ENDPOINTS = {
    ("tiktok", "keyword"): ("/v1/tiktok/search/keyword", "query", "search_item_list", "cursor"),
    ("tiktok", "hashtag"): ("/v1/tiktok/search/hashtag", "hashtag", "aweme_list", "cursor"),
    ("tiktok", "account"): ("/v3/tiktok/profile/videos", "handle", "aweme_list", "max_cursor"),
    ("tiktok", "sound"): ("/v1/tiktok/song/videos", "clipId", "aweme_list", "cursor"),
    ("instagram", "account"): ("/v1/instagram/user/reels", "handle", "items", "max_id"),
    # Reels search returns views, duration, date, sound and the video link
    ("instagram", "keyword"): ("/v2/instagram/reels/search", "query", "reels", "page"),
    ("instagram", "sound"): ("/v1/instagram/audio/reels", "audio_id", "items", "max_id"),
}
HASHTAG = re.compile(r"#(\w+)")


class ScrapeCreatorsError(RuntimeError):
    pass


class ScrapeCreators:
    name = "scrapecreators"

    def __init__(self, key: str | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self.http = httpx.Client(
            timeout=120, headers={"x-api-key": key or settings().scrapecreators_api_key}, transport=transport
        )

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        r = self.http.get(f"{API}{path}", params=params)
        if r.status_code != 200:
            raise ScrapeCreatorsError(f"{path}: {r.status_code} {r.text[:200]}")
        return r.json()

    def page(
        self, platform: str, kind: str, value: str, cursor: Any = None, params: dict[str, Any] | None = None
    ) -> Page:
        """One results page. next_cursor — position of the next page, None — the results ended."""
        path, param, list_key, cursor_param = ENDPOINTS[(platform, kind)]
        q: dict[str, Any] = {param: value.lstrip("#@"), **(params or {})}
        if cursor:
            q[cursor_param] = cursor
        d = self._get(path, q)
        items = d.get(list_key) or []
        if list_key == "search_item_list":
            items = [x.get("aweme_info") or x for x in items]
        parse = tiktok if platform == "tiktok" else instagram
        cands = [c for c in (parse(i) for i in items) if c]
        nxt = d.get(cursor_param) or d.get("cursor") or d.get("max_id") or d.get("next_page")
        more = d.get("has_more") or d.get("more_available") or d.get("next_page")
        return Page(cands, int(d.get("credits_charged", 1)), len(items), nxt if items and more and nxt else None, q)

    def feed(self, handle: str) -> dict[str, Any]:
        """Recent videos of our own account (first page, sort_by=latest), raw answer: post numbers and the author with
        followers. The profile method may answer "no account" for a fresh account, so everything comes from here."""
        return self._get("/v3/tiktok/profile/videos", {"handle": handle.lstrip("@"), "sort_by": "latest"})

    def video(self, url: str) -> dict[str, Any]:
        """One video by link, raw answer (aweme_detail) — checking an owner's link and measuring an old post."""
        return self._get("/v2/tiktok/video", {"url": url})

    def ig_post(self, url: str) -> dict[str, Any]:
        """One Instagram post or Reel by link (an owner's link), raw answer."""
        return self._get("/v1/instagram/post", {"url": url})

    def sound(self, sound_id: str) -> tuple[dict[str, Any], int]:
        """TikTok sound measurement: how many videos use it (user_count) — for trends."""
        d = self._get("/v1/tiktok/song", {"clipId": sound_id})
        m = d.get("music_info") or d.get("music") or d
        return sound(m), int(d.get("credits_charged", 1))


def best_video(v: dict[str, Any]) -> str | None:
    """The highest resolution among the video variants, H.264 on a tie. download_addr is a watermarked copy."""
    opts = [
        (b.get("play_addr") or {}, not b.get("is_bytevc1"), b.get("bit_rate") or 0) for b in v.get("bit_rate") or []
    ]
    opts += [
        (v.get(k) or {}, k != "play_addr_bytevc1", 0) for k in ("play_addr_h264", "play_addr", "play_addr_bytevc1")
    ]
    opts = [(a, h264, br) for a, h264, br in opts if a.get("url_list")]
    if not opts:
        return None
    best = max(opts, key=lambda o: ((o[0].get("width") or 0) * (o[0].get("height") or 0), o[1], o[2]))
    return best[0]["url_list"][0]


def sound(m: dict[str, Any]) -> dict[str, Any]:
    """The video's sound: id, title, original or not, has a voice, language by TikTok, how many videos use it (uses)."""
    song = m.get("matched_song") or {}
    original = m.get("is_original_sound") if "is_original_sound" in m else m.get("is_original")
    return {
        "id": m.get("id_str") or (str(m["id"]) if m.get("id") else None),
        "track": m.get("title"),
        "artist": m.get("author"),
        "original": original,
        "commercial": m.get("is_commerce_music"),
        "voice": m.get("has_human_voice"),
        "song": {"title": song.get("title"), "artist": song.get("author")} if song.get("title") else None,
        "duration": m.get("duration"),
        "uses": m.get("user_count") or None,  # 0 for a single video means "unknown", not "zero"
        "created": m.get("create_time") or None,
        "language": (m.get("language") or "").lower() or None,
    }


def cover_url(v: dict[str, Any]) -> str | None:
    """Cover as JPEG: some TikTok links are HEIC, which Pillow cannot read."""
    urls = [u for k in ("cover", "origin_cover", "dynamic_cover") for u in (v.get(k) or {}).get("url_list") or []]
    jpeg = [u for u in urls if u.split("?")[0].lower().endswith((".jpeg", ".jpg"))]
    return (jpeg or urls or [None])[0]


def _ai_label(i: dict[str, Any]) -> bool:
    """TikTok "AI-generated" label: the field depends on the answer version — we check the known variants."""
    info = i.get("aigc_info") or {}
    return bool(
        info.get("aigc_label_type")
        or info.get("created_by_ai")
        or i.get("aigc_label_type")
        or i.get("is_ai_generated")
        or (i.get("ai_gc_label") or {}).get("label_type")
    )


def tiktok(i: dict[str, Any]) -> Candidate | None:
    if not i.get("aweme_id"):
        return None
    a, st, v = i.get("author") or {}, i.get("statistics") or {}, i.get("video") or {}
    handle = a.get("unique_id") or ""
    dur = v.get("duration")
    desc = i.get("desc") or ""
    cover = cover_url(v)
    return Candidate(
        platform="tiktok",
        post_id=str(i["aweme_id"]),
        url=f"https://www.tiktok.com/@{handle}/video/{i['aweme_id']}",
        kind="carousel" if i.get("image_post_info") else "video",
        author=handle.lower() or None,
        author_followers=a.get("follower_count") or None,
        author_bio=a.get("signature") or "",
        caption=desc,
        posted_at=datetime.fromtimestamp(i["create_time"], UTC) if i.get("create_time") else None,
        duration_s=dur / 1000 if dur and dur > 1000 else dur,
        media_url=best_video(v),
        cover_url=cover,
        hashtags=[h.lower() for h in HASHTAG.findall(desc)],
        metrics={
            "views": st.get("play_count"),
            "likes": st.get("digg_count"),
            "comments": st.get("comment_count"),
            "reposts": st.get("share_count"),
            "saves": st.get("collect_count"),
        },
        sound=sound(i.get("music") or {}),
        ai_label=_ai_label(i),
        tech={"width": v.get("width"), "height": v.get("height"), "verified": bool(a.get("custom_verify"))},
    )


def instagram(i: dict[str, Any]) -> Candidate | None:
    """An Instagram Reel from three ScrapeCreators answers: author's reels (user/reels), Reels search (reels/search) and
    a post by link (post → data.xdt_shortcode_media). Field names differ — we take the first one found."""
    i = i.get("media") or i.get("xdt_shortcode_media") or i
    code = i.get("shortcode") or i.get("code")
    if not code:
        return None
    o = i.get("owner") or i.get("user") or {}
    taken = i.get("taken_at") or i.get("taken_at_timestamp")
    posted = (
        datetime.fromtimestamp(taken, UTC)
        if isinstance(taken, int | float)
        else datetime.fromisoformat(taken.replace("Z", "+00:00"))
        if taken
        else None
    )
    cap = i.get("caption")
    cap = (cap.get("text") if isinstance(cap, dict) else cap) or ""
    if not cap:
        edges = (i.get("edge_media_to_caption") or {}).get("edges") or []
        cap = ((edges[0] if edges else {}).get("node") or {}).get("text") or ""
    music = (i.get("clips_metadata") or {}).get("music_info") or {}
    asset = music.get("music_asset_info") or {}
    attr = i.get("clips_music_attribution_info") or {}
    sid = asset.get("audio_cluster_id") or asset.get("audio_id") or attr.get("audio_id")
    cover = (
        i.get("thumbnail_src")
        or i.get("display_url")
        or (((i.get("image_versions2") or {}).get("candidates") or [{}])[0]).get("url")
    )
    likes = i.get("like_count") or (i.get("edge_media_preview_like") or {}).get("count")
    dims = i.get("dimensions") or {}
    return Candidate(
        platform="instagram",
        post_id=code,
        url=i.get("url") or f"https://www.instagram.com/reel/{code}/",
        author=(o.get("username") or "").lower() or None,
        author_followers=o.get("follower_count"),
        caption=cap,
        posted_at=posted,
        duration_s=i.get("video_duration"),
        media_url=i.get("video_url") or ((i.get("video_versions") or [{}])[0]).get("url"),
        cover_url=cover,
        hashtags=[h.lower() for h in HASHTAG.findall(cap)],
        metrics={
            "views": i.get("play_count")
            or i.get("ig_play_count")
            or i.get("video_play_count")
            or i.get("view_count")
            or i.get("video_view_count"),
            "likes": likes,
            "comments": i.get("comment_count"),
        },
        sound={
            "id": str(sid),
            "track": asset.get("title") or attr.get("song_name"),
            "artist": asset.get("display_artist") or attr.get("artist_name"),
            "original": bool(attr.get("uses_original_audio")),
            "trending": bool((music.get("music_consumption_info") or {}).get("is_trending_in_clips")),
        }
        if sid
        else {},
        ai_label=bool(i.get("ai_label_info") or i.get("gen_ai_detection_method")),
        tech={
            "width": i.get("original_width") or dims.get("width"),
            "height": i.get("original_height") or dims.get("height"),
            "verified": bool(o.get("is_verified")),
        },
    )
