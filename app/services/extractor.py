from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote

from app.config import DEFAULT_USER_AGENT, build_cookie_opts
from app.services.bilibili import create_ytdlp
from app.services.douyin_fallback import parse_douyin_metadata
from app.services.url_parser import detect_platform

_EXTRACT_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ytdlp-extract")


def format_duration(seconds: int | float | None) -> str:
    if seconds is None:
        return "未知"
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_bytes(size: int | float | None) -> str | None:
    if not size or size <= 0:
        return None
    units = ("B", "KB", "MB", "GB")
    val = float(size)
    for unit in units:
        if val < 1024.0 or unit == units[-1]:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return None


def classify_ytdlp_error(err: Exception, platform_id: str = "other", cookie_mode: str = "auto") -> dict[str, str]:
    """Translate raw yt-dlp exceptions into user-friendly Chinese diagnostics."""
    raw = str(err).strip()
    lower = raw.lower()

    if any(
        kw in lower
        for kw in (
            "could not copy chrome cookie",
            "failed to decrypt",
            "dpapi",
            "app-bound",
            "cookie database",
            "cookiesfrombrowser",
            "sqlite",
            "permission denied",
            "cannot find cookie",
        )
    ):
        return {
            "code": "BROWSER_COOKIE_ERROR",
            "message": "从浏览器读取 Cookie 失败（新版 Chrome/Edge 加密或数据库被占用）",
            "suggestion": "Windows 下推荐改用「cookies.txt」方式：用浏览器插件导出 cookies.txt 后在「Cookie 配置」中上传。",
            "detail": raw,
        }

    if any(
        kw in lower
        for kw in (
            "fresh cookies",
            "cookies are needed",
            "sign in",
            "login",
            "logged in",
            "not a bot",
            "confirm you’re not a bot",
            "confirm you're not a bot",
            "http error 401",
            "unauthorized",
            "please log in",
        )
    ):
        return {
            "code": "COOKIE_REQUIRED",
            "message": "该视频或平台需要登录态 Cookie 才能解析",
            "suggestion": "请点击右上角「Cookie 配置」，导入或粘贴有效的 cookies.txt 后再试。",
            "detail": raw,
        }

    if any(
        kw in lower
        for kw in (
            "http error 403",
            "http error 412",
            "http error 429",
            "too many requests",
            "captcha",
            "verify",
            "blocked",
            "风控",
        )
    ):
        extra = "建议更新 Cookie 或稍后再试。" if cookie_mode != "none" else "建议配置 cookies.txt 后重试。"
        return {
            "code": "ANTI_BOT",
            "message": "触发平台反爬/风控限制，暂时拒绝访问",
            "suggestion": f"{extra}若近期频繁出现，可尝试点击右上角「更新 yt-dlp」升级内核。",
            "detail": raw,
        }

    if any(
        kw in lower
        for kw in (
            "http error 404",
            "video unavailable",
            "unavailable",
            "private video",
            "deleted",
            "removed",
            "does not exist",
            "404 not found",
            "not available in your country",
        )
    ):
        return {
            "code": "VIDEO_UNAVAILABLE",
            "message": "视频不存在、已被删除、设为私密或受地区限制",
            "suggestion": "请先在浏览器中确认该链接是否仍可正常播放。",
            "detail": raw,
        }

    if any(
        kw in lower
        for kw in (
            "timed out",
            "timeout",
            "connection",
            "ssl",
            "urlopen error",
            "name or service not known",
            "getaddrinfo failed",
            "proxy",
            "network is unreachable",
            "giving up after",
        )
    ):
        if platform_id == "bilibili":
            return {
                "code": "NETWORK_ERROR",
                "message": "连接 B 站或其视频 CDN 超时，网络链路可能不稳定",
                "suggestion": "请检查 B 站视频 CDN（如 upos-*）的连通性和代理设置；可尝试切换代理线路或调整代理规则后重试。",
                "detail": raw,
            }
        return {
            "code": "NETWORK_ERROR",
            "message": "网络请求超时或无法连接到目标平台",
            "suggestion": "请检查本机网络连接或代理设置（如访问 YouTube 需确保网络通畅）。",
            "detail": raw,
        }

    if "unsupported url" in lower:
        return {
            "code": "UNSUPPORTED_URL",
            "message": "当前版本暂不支持该链接格式",
            "suggestion": "请确认粘贴的是单个视频详情页链接，或尝试更新 yt-dlp 内核。",
            "detail": raw,
        }

    if "ffmpeg" in lower and ("not installed" in lower or "not found" in lower):
        return {
            "code": "FFMPEG_MISSING",
            "message": "未检测到 FFmpeg，无法执行音视频合并或转码",
            "suggestion": "请先安装 FFmpeg（Windows: winget install Gyan.FFmpeg）并重启本服务。",
            "detail": raw,
        }

    hint = "若为抖音/B站/小红书链接，建议先配置 cookies.txt 并确保 yt-dlp 为最新版本。"
    if platform_id == "youtube":
        hint = "若为 YouTube 链接，请检查网络代理环境或尝试配置 cookies.txt。"

    return {
        "code": "EXTRACT_FAILED",
        "message": "视频信息解析失败",
        "suggestion": hint,
        "detail": raw,
    }


def _estimate_size(fmt: dict[str, Any] | None, duration: float | None) -> int | None:
    if not fmt:
        return None
    size = fmt.get("filesize") or fmt.get("filesize_approx")
    if size:
        return int(size)
    tbr = fmt.get("tbr")
    if tbr and duration:
        return int((float(tbr) * 1000.0 / 8.0) * float(duration))
    return None


def _friendly_vcodec(vcodec: str | None) -> str:
    vc = (vcodec or "").lower()
    if vc.startswith("avc"):
        return "H.264"
    if vc.startswith(("hev", "hvc", "h265")):
        return "HEVC"
    if vc.startswith("av01"):
        return "AV1"
    if vc.startswith("vp9") or vc.startswith("vp09"):
        return "VP9"
    return vcodec or "默认编码"


def _build_format_options(info: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    formats = info.get("formats") or []
    duration = info.get("duration")

    audio_streams = [
        f
        for f in formats
        if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")
    ]
    best_audio = max(
        audio_streams,
        key=lambda f: (1 if str(f.get("acodec", "")).startswith("mp4a") else 0, f.get("abr") or f.get("tbr") or 0),
        default=None,
    )
    best_audio_size = _estimate_size(best_audio, duration) or 0

    video_candidates = [
        f
        for f in formats
        if f.get("vcodec") not in (None, "none") and (f.get("height") or 0) > 0
    ]

    by_height: dict[int, list[dict[str, Any]]] = {}
    for f in video_candidates:
        h = int(f["height"])
        by_height.setdefault(h, []).append(f)

    sorted_heights = sorted(by_height.keys(), reverse=True)
    max_height = sorted_heights[0] if sorted_heights else 0

    options: list[dict[str, Any]] = []

    if max_height > 0:
        best_label = f"最佳画质 ({max_height}P · 优先 H.264 MP4)"
    else:
        best_label = "最佳画质 (自动合并 · MP4)"

    options.append(
        {
            "id": "best",
            "label": best_label,
            "kind": "video",
            "ext": "mp4",
            "height": max_height or None,
            "codec": "优先 H.264 + AAC",
            "size_text": None,
            "badge": "推荐",
        }
    )

    for h in sorted_heights:
        group = by_height[h]
        # Prefer H.264 (avc1) stream if available at this resolution
        chosen = max(
            group,
            key=lambda f: (
                1 if str(f.get("vcodec", "")).lower().startswith("avc") else 0,
                1 if f.get("acodec") not in (None, "none") else 0,
                f.get("fps") or 0,
                f.get("tbr") or 0,
            ),
        )
        v_size = _estimate_size(chosen, duration)
        has_audio = chosen.get("acodec") not in (None, "none")
        total_est = v_size if (v_size and has_audio) else ((v_size + best_audio_size) if v_size else None)

        fps = chosen.get("fps")
        fps_text = f"{int(round(fps))}fps" if fps and fps > 31 else None
        codec_name = _friendly_vcodec(chosen.get("vcodec"))

        tag_parts = [codec_name]
        if fps_text:
            tag_parts.append(fps_text)
        if not has_audio:
            tag_parts.append("自动合并音频")

        quality_tag = f"{h}P"
        if h >= 2160:
            quality_tag = f"4K ({h}P)"
        elif h >= 1440:
            quality_tag = f"2K ({h}P)"

        options.append(
            {
                "id": f"height_{h}",
                "label": f"{quality_tag} MP4",
                "kind": "video",
                "ext": "mp4",
                "height": h,
                "codec": " · ".join(tag_parts),
                "size_text": format_bytes(total_est),
                "badge": "HD" if h >= 1080 else None,
            }
        )

    options.append(
        {
            "id": "audio_mp3",
            "label": "仅音频 · MP3 (192kbps)",
            "kind": "audio",
            "ext": "mp3",
            "height": None,
            "codec": "FFmpeg 转码",
            "size_text": format_bytes(best_audio_size) if best_audio_size else None,
            "badge": "音频",
        }
    )
    options.append(
        {
            "id": "audio_m4a",
            "label": "仅音频 · M4A (原声高音质)",
            "kind": "audio",
            "ext": "m4a",
            "height": None,
            "codec": "AAC 原生封装",
            "size_text": format_bytes(best_audio_size) if best_audio_size else None,
            "badge": "音频",
        }
    )
    return options, max_height


def _extract_sync(url: str, cookie_opts: dict[str, Any]) -> dict[str, Any]:
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "http_headers": {"User-Agent": DEFAULT_USER_AGENT},
        **cookie_opts,
    }
    with create_ytdlp(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if isinstance(info, dict) and info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ValueError("该合集/列表为空，未能解析到可下载的视频。")
        info = entries[0]

    return info


async def parse_video(
    url: str,
    original_url: str,
    cookie_mode: str = "auto",
    browser: str | None = None,
) -> dict[str, Any]:
    """Run synchronous yt-dlp extraction in a dedicated thread pool."""
    cookie_opts = build_cookie_opts(cookie_mode, browser)
    platform_info = detect_platform(url)

    loop = asyncio.get_running_loop()
    try:
        info = await loop.run_in_executor(_EXTRACT_EXECUTOR, _extract_sync, url, cookie_opts)
    except Exception as exc:
        if platform_info["id"] == "douyin":
            try:
                return await loop.run_in_executor(
                    _EXTRACT_EXECUTOR,
                    parse_douyin_metadata,
                    url,
                    original_url,
                    cookie_opts,
                )
            except Exception as fb_exc:
                raise RuntimeError(classify_ytdlp_error(fb_exc, platform_info["id"], cookie_mode)) from fb_exc
        raise RuntimeError(classify_ytdlp_error(exc, platform_info["id"], cookie_mode)) from exc

    format_options, max_height = _build_format_options(info)
    thumbnail = info.get("thumbnail") or ""
    proxy_thumb = f"/api/proxy/image?url={quote(thumbnail, safe='')}" if thumbnail else ""

    uploader = info.get("uploader") or info.get("channel") or info.get("creator") or "未知作者"
    duration = info.get("duration")

    hint = None
    if platform_info["id"] == "bilibili" and not cookie_opts and max_height and max_height <= 720:
        hint = "未检测到 Cookie，B站默认仅返回 720P 以下清晰度；配置 cookies.txt 后可解锁 1080P+ 高画质。"

    return {
        "id": str(info.get("id") or "video"),
        "title": info.get("title") or "未命名视频",
        "uploader": uploader,
        "duration": duration,
        "duration_text": format_duration(duration),
        "thumbnail": thumbnail,
        "proxy_thumbnail": proxy_thumb,
        "webpage_url": info.get("webpage_url") or url,
        "resolved_url": url,
        "original_url": original_url,
        "platform": platform_info,
        "view_count": info.get("view_count"),
        "like_count": info.get("like_count"),
        "description": (info.get("description") or "")[:300],
        "formats": format_options,
        "hint": hint,
    }
