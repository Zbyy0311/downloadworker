from __future__ import annotations

import http.cookiejar
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote

import httpx

from app.services.url_parser import detect_platform

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

_VIDEO_ID_RE = re.compile(r"(?:/(?:share/)?(?:video|note)/|modal_id=)(\d+)")
_ROUTER_DATA_RE = re.compile(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", re.S)


def extract_douyin_video_id(url: str) -> str | None:
    match = _VIDEO_ID_RE.search(url or "")
    return match.group(1) if match else None


def load_cookie_jar(cookie_opts: dict[str, Any]) -> http.cookiejar.CookieJar | None:
    """Load cookies from yt-dlp cookiefile or cookiesfrombrowser options."""
    cookiefile = cookie_opts.get("cookiefile")
    cookiesfrombrowser = cookie_opts.get("cookiesfrombrowser")
    if not cookiefile and not cookiesfrombrowser:
        return None

    if cookiefile:
        jar = http.cookiejar.MozillaCookieJar()
        try:
            jar.load(str(cookiefile), ignore_discard=True, ignore_expires=True)
            return jar
        except Exception:
            pass

    try:
        from yt_dlp.cookies import load_cookies

        return load_cookies(cookiefile, cookiesfrombrowser, ydl=None)
    except Exception:
        return None


def _fmt_duration(seconds: int | float | None) -> str:
    if seconds is None:
        return "未知"
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _fmt_bytes(size: int | float | None) -> str | None:
    if not size or size <= 0:
        return None
    units = ("B", "KB", "MB", "GB")
    val = float(size)
    for unit in units:
        if val < 1024.0 or unit == units[-1]:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return None


def fetch_douyin_item(url: str, cookie_opts: dict[str, Any]) -> dict[str, Any]:
    """Fetch watermark-free Douyin video metadata & stream URL via iesdouyin share page."""
    video_id = extract_douyin_video_id(url)
    if not video_id:
        raise ValueError("未能从该抖音链接中识别出视频 ID，请确认粘贴的是单个视频链接。")

    share_url = f"https://www.iesdouyin.com/share/video/{video_id}/"
    jar = load_cookie_jar(cookie_opts)
    headers = {
        "User-Agent": MOBILE_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }

    with httpx.Client(cookies=jar, follow_redirects=True, timeout=15.0, headers=headers) as client:
        resp = client.get(share_url)
        resp.raise_for_status()
        html = resp.text

        match = _ROUTER_DATA_RE.search(html)
        if not match:
            raise RuntimeError("Fresh cookies are needed for Douyin (_ROUTER_DATA missing)")

        router_data = json.loads(match.group(1))
        loader_data = router_data.get("loaderData") or {}

        item = None
        for val in loader_data.values():
            if isinstance(val, dict) and isinstance(val.get("videoInfoRes"), dict):
                items = val["videoInfoRes"].get("item_list") or []
                if items:
                    item = items[0]
                    break

        if not isinstance(item, dict):
            raise RuntimeError("Fresh cookies are needed for Douyin (empty videoInfoRes)")

        video = item.get("video") or {}
        play_urls = (video.get("play_addr") or {}).get("url_list") or []
        if not play_urls:
            raise RuntimeError("Fresh cookies are needed for Douyin (missing play_addr)")

        play_url = str(play_urls[0]).replace("playwm", "play")

        cover_urls = (
            (video.get("origin_cover") or {}).get("url_list")
            or (video.get("cover") or {}).get("url_list")
            or []
        )
        thumbnail = str(cover_urls[0]) if cover_urls else ""

        content_length: int | None = None
        try:
            head_resp = client.head(play_url, headers={"User-Agent": MOBILE_UA, "Referer": "https://www.iesdouyin.com/"}, timeout=6.0)
            if head_resp.status_code == 200 and head_resp.headers.get("content-length"):
                content_length = int(head_resp.headers["content-length"])
        except Exception:
            pass

    duration_ms = video.get("duration")
    duration_sec = round(float(duration_ms) / 1000.0, 2) if duration_ms else None
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)

    author = item.get("author") or {}
    stats = item.get("statistics") or {}
    title = (item.get("desc") or "").strip() or f"抖音视频_{video_id}"

    return {
        "video_id": str(item.get("aweme_id") or video_id),
        "title": title,
        "uploader": author.get("nickname") or "未知作者",
        "duration": duration_sec,
        "width": width,
        "height": height,
        "thumbnail": thumbnail,
        "play_url": play_url,
        "content_length": content_length,
        "view_count": stats.get("play_count"),
        "like_count": stats.get("digg_count"),
        "webpage_url": f"https://www.douyin.com/video/{video_id}",
    }


def parse_douyin_metadata(url: str, original_url: str, cookie_opts: dict[str, Any]) -> dict[str, Any]:
    """Return normalized metadata dict matching extractor.parse_video output."""
    item = fetch_douyin_item(url, cookie_opts)
    w, h = item["width"], item["height"]
    short_side = min(w, h) if (w > 0 and h > 0) else max(w, h)
    p_label = f"{short_side}P" if short_side > 0 else "原画"
    size_text = _fmt_bytes(item["content_length"])
    thumb = item["thumbnail"]

    formats = [
        {
            "id": "best",
            "label": f"无水印原画 ({p_label} · MP4)",
            "kind": "video",
            "ext": "mp4",
            "height": short_side or None,
            "codec": "H.264 / MP4 直链",
            "size_text": size_text,
            "badge": "推荐",
        },
        {
            "id": "audio_mp3",
            "label": "仅音频 · MP3 (192kbps)",
            "kind": "audio",
            "ext": "mp3",
            "height": None,
            "codec": "FFmpeg 提取",
            "size_text": None,
            "badge": "音频",
        },
        {
            "id": "audio_m4a",
            "label": "仅音频 · M4A (原声高音质)",
            "kind": "audio",
            "ext": "m4a",
            "height": None,
            "codec": "FFmpeg 提取",
            "size_text": None,
            "badge": "音频",
        },
    ]

    return {
        "id": item["video_id"],
        "title": item["title"],
        "uploader": item["uploader"],
        "duration": item["duration"],
        "duration_text": _fmt_duration(item["duration"]),
        "thumbnail": thumb,
        "proxy_thumbnail": f"/api/proxy/image?url={quote(thumb, safe='')}" if thumb else "",
        "webpage_url": item["webpage_url"],
        "resolved_url": url,
        "original_url": original_url,
        "platform": detect_platform(url),
        "view_count": item["view_count"],
        "like_count": item["like_count"],
        "description": item["title"][:300],
        "formats": formats,
        "hint": None,
    }
