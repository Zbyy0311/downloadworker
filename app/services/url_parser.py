from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import DEFAULT_USER_AGENT

# Match http(s) URLs stopping before whitespace, CJK characters, fullwidth punctuation, or brackets/quotes
_HTTP_URL_RE = re.compile(
    r"https?://[^\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef<>\"'`\[\]()（）【】「」『』]+",
    re.IGNORECASE,
)

# Match bare known domains without scheme (e.g. v.douyin.com/xxxx/)
_BARE_DOMAIN_RE = re.compile(
    r"(?<![\w.-])(?:v\.douyin\.com|b23\.tv|bili2233\.cn|xhslink\.com|youtu\.be|www\.bilibili\.com|m\.bilibili\.com|"
    r"www\.douyin\.com|www\.youtube\.com|m\.youtube\.com|www\.xiaohongshu\.com)"
    r"/[^\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef<>\"'`\[\]()（）【】「」『』]*",
    re.IGNORECASE,
)

_SHORT_DOMAINS = {
    "v.douyin.com",
    "b23.tv",
    "bili2233.cn",
    "xhslink.com",
    "youtu.be",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "t.co",
    "dwz.cn",
}


def extract_url_from_text(raw_text: str) -> str:
    """Clean messy app share text and extract the video URL."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("请输入或粘贴视频链接或分享文案。")

    match = _HTTP_URL_RE.search(text)
    if match:
        url = match.group(0)
    else:
        bare = _BARE_DOMAIN_RE.search(text)
        if not bare:
            raise ValueError("未从输入内容中识别到有效的视频链接，请检查后重试。")
        url = "https://" + bare.group(0)

    # Strip trailing ASCII punctuation that often clings to URLs inside prose
    url = url.rstrip(".,;:!?)]}\"'")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("提取到的链接格式无效，请检查后重试。")
    return url


def _is_login_or_captcha_redirect(target_url: str) -> bool:
    lower = target_url.lower()
    return any(
        kw in lower
        for kw in (
            "/login",
            "passport.",
            "captcha",
            "verify",
            "security-check",
            "account/login",
        )
    )


def _is_host_or_subdomain(host: str, domain: str) -> bool:
    """Match a domain itself or a true dot-delimited subdomain."""
    return host == domain or host.endswith("." + domain)


async def resolve_short_url(url: str) -> tuple[str, bool]:
    """Resolve short-link redirects while preserving query parameters and falling back safely."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host not in _SHORT_DOMAINS:
        return url, False

    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=10.0, headers=headers) as client:
            async with client.stream("GET", url) as resp:
                final_url = str(resp.url)
                if not final_url or _is_login_or_captcha_redirect(final_url):
                    return url, False
                return final_url, final_url != url
    except Exception:
        return url, False


def detect_platform(url: str) -> dict[str, Any]:
    """Identify the platform from the resolved URL."""
    host = (urlparse(url).hostname or "").lower()

    if any(_is_host_or_subdomain(host, domain) for domain in ("bilibili.com", "b23.tv", "bili2233.cn")):
        return {"id": "bilibili", "name": "Bilibili", "color": "pink"}
    if "douyin.com" in host or "iesdouyin.com" in host:
        return {"id": "douyin", "name": "抖音", "color": "cyan"}
    if "youtube.com" in host or "youtu.be" in host:
        return {"id": "youtube", "name": "YouTube", "color": "red"}
    if "xiaohongshu.com" in host or "xhslink.com" in host:
        return {"id": "xiaohongshu", "name": "小红书", "color": "rose"}
    if "tiktok.com" in host:
        return {"id": "tiktok", "name": "TikTok", "color": "slate"}
    return {"id": "other", "name": "通用站点", "color": "indigo"}
