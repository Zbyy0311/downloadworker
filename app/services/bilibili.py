from __future__ import annotations

from functools import cached_property
from typing import Any, Iterator
from urllib.parse import urlsplit

import yt_dlp
from yt_dlp.extractor.bilibili import BiliBiliBangumiIE as _BiliBiliBangumiIE
from yt_dlp.extractor.bilibili import BiliBiliIE as _BiliBiliIE


def _media_sources(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        if any(value.get(key) for key in ("baseUrl", "base_url", "url")):
            yield value
        for child in value.values():
            if isinstance(child, (dict, list)):
                yield from _media_sources(child)
    elif isinstance(value, list):
        for child in value:
            yield from _media_sources(child)


def _cdn_priority(url: str) -> int:
    host = (urlsplit(url).hostname or "").lower()
    if host.startswith("upos-") and host.endswith(".bilivideo.com"):
        return 0
    if ".mcdn." in host or host.endswith(".mountaintoys.cn") or host.endswith(".szbdyd.com"):
        return 2
    return 1


def prefer_bilibili_cdn(
    formats: list[dict[str, Any]], play_info: dict[str, Any], attempt: int = 0,
) -> list[dict[str, Any]]:
    """Keep the API's signed alternatives; never manufacture a CDN hostname."""
    sources: dict[str, dict[str, Any]] = {}
    for stream in _media_sources(play_info):
        for key in ("baseUrl", "base_url", "url"):
            primary = stream.get(key)
            if isinstance(primary, str):
                sources[primary] = stream

    def choose(target: dict[str, Any]) -> None:
        primary = target.get("url")
        stream = sources.get(primary)
        if not stream:
            return
        candidates = [primary]
        for key in ("backupUrl", "backup_url"):
            backups = stream.get(key) or []
            candidates.extend([backups] if isinstance(backups, str) else backups)
        candidates = list(dict.fromkeys(
            url for url in candidates
            if isinstance(url, str) and urlsplit(url).scheme in ("http", "https")
        ))
        candidates.sort(key=_cdn_priority)
        if candidates:
            target["url"] = candidates[min(attempt, len(candidates) - 1)]

    for fmt in formats:
        choose(fmt)
        for fragment in fmt.get("fragments") or []:
            choose(fragment)
        if fmt.get("fragments"):
            fmt["url"] = fmt["fragments"][0]["url"]
    return formats


class _BilibiliCDNMixin:
    @cached_property
    def is_logged_in(self) -> bool:
        # SESSDATA may be revoked before its cookie expiry date. Treating its
        # presence as proof of login makes upstream trust a 480p webpage result
        # instead of fetching all formats from the play API.
        if not super().is_logged_in:
            return False
        try:
            account = self._download_json(
                "https://api.bilibili.com/x/web-interface/nav", None,
                note="Checking Bilibili session", fatal=False,
            )
        except Exception:
            return True
        if isinstance(account, dict):
            if account.get("code") == -101:
                return False
            logged_in = (account.get("data") or {}).get("isLogin")
            if isinstance(logged_in, bool):
                return logged_in
        # A temporary network/API failure does not prove the session expired.
        return True

    def extract_formats(self, play_info: dict[str, Any]) -> list[dict[str, Any]]:
        formats = super().extract_formats(play_info)
        attempt = self.get_param("bilibili_cdn_attempt", 0)
        return prefer_bilibili_cdn(formats, play_info, attempt)


# Matching class names preserve yt-dlp's ie_key when a short link redirects.
class BiliBiliIE(_BilibiliCDNMixin, _BiliBiliIE):
    pass


class BiliBiliBangumiIE(_BilibiliCDNMixin, _BiliBiliBangumiIE):
    pass


def create_ytdlp(options: dict[str, Any]) -> yt_dlp.YoutubeDL:
    ydl = yt_dlp.YoutubeDL(options)
    ydl.add_info_extractor(BiliBiliIE(ydl))
    ydl.add_info_extractor(BiliBiliBangumiIE(ydl))
    return ydl
