from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
from urllib.parse import urlparse
import uuid

import httpx

from app.config import DEFAULT_USER_AGENT, DOWNLOADS_DIR, build_cookie_opts
from app.services.bilibili import create_ytdlp
from app.services.douyin_fallback import MOBILE_UA, fetch_douyin_item, load_cookie_jar
from app.services.extractor import classify_ytdlp_error, format_bytes, format_duration
from app.services.url_parser import detect_platform

_DOWNLOAD_EXECUTOR = ThreadPoolExecutor(max_workers=3, thread_name_prefix="ytdlp-download")

_WIN_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_windows_filename(name: str, max_len: int = 80) -> str:
    """Sanitize filename for Windows while preserving CJK characters and keeping length bounded."""
    cleaned = _WIN_ILLEGAL_RE.sub("_", name or "untitled").strip(" .")
    if not cleaned:
        cleaned = "untitled"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned


@dataclass
class DownloadTask:
    id: str
    url: str
    title: str
    format_id: str
    format_label: str
    status: str = "queued"
    percent: float = 0.0
    speed: float | None = None
    speed_text: str = "--"
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    eta: int | None = None
    eta_text: str = "--"
    stage_text: str = "等待开始..."
    filepath: str | None = None
    filename: str | None = None
    error: dict[str, str] | None = None
    created_at: float = field(default_factory=time.time)
    subscribers: list[asyncio.Queue[dict[str, Any]]] = field(default_factory=list, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "title": self.title,
            "format_id": self.format_id,
            "format_label": self.format_label,
            "status": self.status,
            "percent": round(self.percent, 1),
            "speed": self.speed,
            "speed_text": self.speed_text,
            "downloaded_bytes": self.downloaded_bytes,
            "downloaded_text": format_bytes(self.downloaded_bytes) or "0 B",
            "total_bytes": self.total_bytes,
            "total_text": format_bytes(self.total_bytes) or "未知",
            "eta": self.eta,
            "eta_text": self.eta_text,
            "stage_text": self.stage_text,
            "filepath": self.filepath,
            "filename": self.filename,
            "error": self.error,
            "created_at": self.created_at,
        }


class DownloadManager:
    def __init__(self) -> None:
        self._tasks: dict[str, DownloadTask] = {}

    def get_task(self, task_id: str) -> DownloadTask | None:
        return self._tasks.get(task_id)

    def subscribe(self, task_id: str) -> asyncio.Queue[dict[str, Any]] | None:
        task = self._tasks.get(task_id)
        if not task:
            return None
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        task.subscribers.append(queue)
        return queue

    def unsubscribe(self, task_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        task = self._tasks.get(task_id)
        if task and queue in task.subscribers:
            task.subscribers.remove(queue)

    def _notify(self, loop: asyncio.AbstractEventLoop, task: DownloadTask) -> None:
        snapshot = task.to_dict()

        def _dispatch() -> None:
            for q in list(task.subscribers):
                try:
                    if q.full():
                        q.get_nowait()
                    q.put_nowait(snapshot)
                except Exception:
                    pass

        loop.call_soon_threadsafe(_dispatch)

    def _build_download_opts(
        self,
        format_id: str,
        cookie_opts: dict[str, Any],
        progress_hook: Any,
        pp_hook: Any,
        platform_id: str = "other",
    ) -> dict[str, Any]:
        format_tag = sanitize_windows_filename(format_id or "best", max_len=24).replace("%", "_")
        base_opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "windowsfilenames": True,
            "restrictfilenames": False,
            "outtmpl": str(DOWNLOADS_DIR / f"%(title).64s [%(id)s] [{format_tag}].%(ext)s"),
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [pp_hook],
            "http_headers": {"User-Agent": DEFAULT_USER_AGENT},
            "retries": 3,
            "fragment_retries": 3,
            **cookie_opts,
        }

        if platform_id == "bilibili":
            # DASH streams are single HTTP files: fragment concurrency has no
            # effect here. Bounded Range requests keep slow MCDN connections
            # from stalling an entire stream and preserve yt-dlp's .part resume.
            base_opts.update({
                "http_chunk_size": 1024 * 1024,
                "socket_timeout": 15,
                "retries": 5,
                "fragment_retries": 5,
                "continuedl": True,
                "http_headers": {
                    "User-Agent": DEFAULT_USER_AGENT,
                    "Referer": "https://www.bilibili.com/",
                },
            })

        if format_id == "audio_mp3":
            base_opts.update(
                {
                    "format": "bestaudio/best",
                    "postprocessors": [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": "mp3",
                            "preferredquality": "192",
                        }
                    ],
                }
            )
            return base_opts

        if format_id == "audio_m4a":
            base_opts.update(
                {
                    "format": "bestaudio[ext=m4a]/bestaudio/best",
                    "postprocessors": [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": "m4a",
                            "preferredquality": "0",
                        }
                    ],
                }
            )
            return base_opts

        # Video download: prioritize H.264 (avc1) + AAC (mp4a) and mux into .mp4
        if format_id.startswith("height_"):
            try:
                height = int(format_id.split("_", 1)[1])
            except ValueError:
                height = 1080
            fmt_selector = (
                f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio/"
                f"best[height<={height}][vcodec^=avc1]/"
                f"bestvideo[height<={height}]+bestaudio/"
                f"best[height<={height}]/best"
            )
        else:
            fmt_selector = (
                "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                "bestvideo[vcodec^=avc1]+bestaudio/"
                "best[vcodec^=avc1]/"
                "bestvideo+bestaudio/best"
            )

        base_opts.update(
            {
                "format": fmt_selector,
                "merge_output_format": "mp4",
                "format_sort": ["vcodec:h264", "acodec:aac", "ext:mp4:m4a"],
            }
        )
        return base_opts

    def _run_download_sync(
        self,
        loop: asyncio.AbstractEventLoop,
        task: DownloadTask,
        cookie_opts: dict[str, Any],
    ) -> None:
        DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
        final_paths: list[str] = []
        last_notify = 0.0

        def progress_hook(d: dict[str, Any]) -> None:
            nonlocal last_notify
            status = d.get("status")
            now = time.monotonic()

            if status == "downloading":
                downloaded = int(d.get("downloaded_bytes") or 0)
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                total_int = int(total) if total else None
                speed = d.get("speed")
                eta = d.get("eta")

                pct = 0.0
                if total_int and total_int > 0:
                    pct = min(99.9, (downloaded / total_int) * 100.0)
                else:
                    pct_str = str(d.get("_percent_str") or "").replace("%", "").strip()
                    try:
                        pct = float(pct_str)
                    except ValueError:
                        pass

                task.status = "downloading"
                task.percent = pct
                task.downloaded_bytes = downloaded
                task.total_bytes = total_int
                task.speed = float(speed) if speed else None
                task.speed_text = f"{format_bytes(speed)}/s" if speed else "计算中..."
                task.eta = int(eta) if eta is not None else None
                task.eta_text = format_duration(eta) if eta is not None else "--"
                task.stage_text = "正在下载媒体流..."

                if now - last_notify >= 0.15:
                    last_notify = now
                    self._notify(loop, task)

            elif status == "finished":
                fn = d.get("filename")
                if fn:
                    final_paths.append(fn)
                task.status = "merging"
                task.percent = 99.0
                task.speed_text = "--"
                task.eta_text = "00:00"
                task.stage_text = "下载完成，正在调用 FFmpeg 合并/处理..."
                last_notify = now
                self._notify(loop, task)

        def pp_hook(d: dict[str, Any]) -> None:
            status = d.get("status")
            info_dict = d.get("info_dict") or {}
            if status == "started":
                task.status = "merging"
                task.stage_text = f"正在执行后处理 ({d.get('postprocessor', 'FFmpeg')})..."
                self._notify(loop, task)
            elif status == "finished":
                fp = info_dict.get("filepath")
                if fp:
                    final_paths.append(fp)

        platform_id = detect_platform(task.url)["id"]
        ydl_opts = self._build_download_opts(task.format_id, cookie_opts, progress_hook, pp_hook, platform_id)

        try:
            task.status = "downloading"
            task.stage_text = "正在连接媒体源..."
            self._notify(loop, task)

            attempts = 3 if platform_id == "bilibili" else 1
            selected_format: str | None = None
            for attempt in range(attempts):
                try:
                    attempt_opts = {**ydl_opts, "bilibili_cdn_attempt": attempt}
                    if selected_format:
                        # A CDN retry must resume the same representations,
                        # even if the API changes the formats it advertises.
                        attempt_opts["format"] = selected_format
                    with create_ytdlp(attempt_opts) as ydl:
                        if platform_id == "bilibili":
                            metadata = ydl.extract_info(task.url, download=False)
                            selected_format = metadata.get("format_id")
                            info = ydl.process_ie_result(metadata, download=True)
                        else:
                            info = ydl.extract_info(task.url, download=True)
                    break
                except Exception as exc:
                    code = classify_ytdlp_error(exc, platform_id)["code"]
                    if attempt + 1 >= attempts or code not in ("NETWORK_ERROR", "ANTI_BOT"):
                        raise
                    task.speed = None
                    task.speed_text = "--"
                    task.eta = None
                    task.eta_text = "--"
                    task.stage_text = "当前 B站节点连接失败，正在切换备用 CDN 并续传..."
                    self._notify(loop, task)

            resolved_file: Path | None = None
            if isinstance(info, dict):
                if info.get("title"):
                    task.title = str(info["title"])
                req_downloads = info.get("requested_downloads") or []
                for item in req_downloads:
                    if isinstance(item, dict) and item.get("filepath") and Path(item["filepath"]).exists():
                        resolved_file = Path(item["filepath"])
                        break
                if resolved_file is None and info.get("filepath") and Path(info["filepath"]).exists():
                    resolved_file = Path(info["filepath"])

            if resolved_file is None:
                for candidate in reversed(final_paths):
                    p = Path(candidate)
                    if p.exists():
                        resolved_file = p
                        break

            # Fallback: if extension changed after merge/audio extract, locate matching stem
            if resolved_file is None and final_paths:
                last_p = Path(final_paths[-1])
                expected_ext = ".mp3" if task.format_id == "audio_mp3" else (".m4a" if task.format_id == "audio_m4a" else ".mp4")
                alt = last_p.with_suffix(expected_ext)
                if alt.exists():
                    resolved_file = alt

            task.status = "completed"
            task.percent = 100.0
            task.speed = None
            task.speed_text = "--"
            task.eta = 0
            task.eta_text = "00:00"
            task.stage_text = "下载并处理完成"
            if resolved_file:
                task.downloaded_bytes = resolved_file.stat().st_size
                task.total_bytes = task.downloaded_bytes
                task.filepath = str(resolved_file.resolve())
                task.filename = resolved_file.name
            self._notify(loop, task)

        except Exception as exc:
            if platform_id == "douyin":
                try:
                    self._download_douyin_fallback(loop, task, cookie_opts)
                    return
                except Exception as fb_exc:
                    exc = fb_exc

            task.status = "error"
            task.stage_text = "下载失败"
            task.speed = None
            task.speed_text = "--"
            task.eta = None
            task.eta_text = "--"
            task.error = classify_ytdlp_error(exc, platform_id)
            self._notify(loop, task)

    def _download_douyin_fallback(
        self,
        loop: asyncio.AbstractEventLoop,
        task: DownloadTask,
        cookie_opts: dict[str, Any],
    ) -> None:
        task.status = "downloading"
        task.stage_text = "正在获取抖音无水印视频直链..."
        self._notify(loop, task)

        item = fetch_douyin_item(task.url, cookie_opts)
        title = item["title"] or task.title
        task.title = title
        safe_title = sanitize_windows_filename(title, max_len=64)
        safe_id = sanitize_windows_filename(item["video_id"], max_len=24)
        mp4_path = DOWNLOADS_DIR / f"{safe_title} [{safe_id}].mp4"

        jar = load_cookie_jar(cookie_opts)
        headers = {
            "User-Agent": MOBILE_UA,
            "Referer": "https://www.iesdouyin.com/",
        }

        start_time = time.monotonic()
        last_notify = 0.0
        downloaded = 0

        with httpx.Client(cookies=jar, follow_redirects=True, timeout=60.0, headers=headers) as client:
            with client.stream("GET", item["play_url"]) as resp:
                resp.raise_for_status()
                total_hdr = resp.headers.get("content-length")
                total_bytes = int(total_hdr) if total_hdr and total_hdr.isdigit() else item.get("content_length")
                task.total_bytes = total_bytes

                with mp4_path.open("wb") as f:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        f.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if now - last_notify >= 0.15:
                            elapsed = max(0.05, now - start_time)
                            speed = downloaded / elapsed
                            pct = min(99.9, (downloaded / total_bytes) * 100.0) if total_bytes else 0.0
                            eta = int((total_bytes - downloaded) / speed) if (total_bytes and speed > 0) else None

                            task.status = "downloading"
                            task.downloaded_bytes = downloaded
                            task.percent = pct
                            task.speed = speed
                            task.speed_text = f"{format_bytes(speed)}/s"
                            task.eta = eta
                            task.eta_text = format_duration(eta) if eta is not None else "--"
                            task.stage_text = "正在下载抖音无水印视频..."
                            last_notify = now
                            self._notify(loop, task)

        final_path = mp4_path
        if task.format_id in ("audio_mp3", "audio_m4a"):
            ffmpeg_bin = shutil.which("ffmpeg")
            if not ffmpeg_bin:
                raise RuntimeError("ffmpeg is not installed")

            task.status = "merging"
            task.percent = 99.0
            task.speed_text = "--"
            task.eta_text = "00:00"
            task.stage_text = "正在调用 FFmpeg 提取音频..."
            self._notify(loop, task)

            if task.format_id == "audio_mp3":
                audio_path = mp4_path.with_suffix(".mp3")
                cmd = [ffmpeg_bin, "-y", "-i", str(mp4_path), "-vn", "-c:a", "libmp3lame", "-b:a", "192k", str(audio_path)]
            else:
                audio_path = mp4_path.with_suffix(".m4a")
                cmd = [ffmpeg_bin, "-y", "-i", str(mp4_path), "-vn", "-c:a", "aac", "-b:a", "192k", str(audio_path)]

            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
            if proc.returncode != 0 or not audio_path.exists():
                raise RuntimeError(f"FFmpeg 音频提取失败: {(proc.stderr or '')[-300:]}")
            mp4_path.unlink(missing_ok=True)
            final_path = audio_path

        task.status = "completed"
        task.percent = 100.0
        task.downloaded_bytes = final_path.stat().st_size
        task.total_bytes = task.downloaded_bytes
        task.speed_text = "--"
        task.eta_text = "00:00"
        task.stage_text = "下载并处理完成"
        task.filepath = str(final_path.resolve())
        task.filename = final_path.name
        self._notify(loop, task)

    async def start_download(
        self,
        url: str,
        format_id: str,
        format_label: str = "",
        title: str = "视频下载",
        cookie_mode: str = "auto",
        browser: str | None = None,
    ) -> DownloadTask:
        cookie_opts = build_cookie_opts(cookie_mode, browser)
        task_id = uuid.uuid4().hex[:12]
        task = DownloadTask(
            id=task_id,
            url=url,
            title=title or "视频下载",
            format_id=format_id or "best",
            format_label=format_label or format_id or "最佳画质",
        )
        self._tasks[task_id] = task

        loop = asyncio.get_running_loop()
        loop.run_in_executor(_DOWNLOAD_EXECUTOR, self._run_download_sync, loop, task, cookie_opts)
        return task


download_manager = DownloadManager()


async def download_cover_image(url: str, title: str, video_id: str) -> dict[str, Any]:
    """Download the video cover thumbnail directly into downloads/ with a safe Windows filename."""
    if not url:
        raise ValueError("当前视频没有可用的封面图地址。")

    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

    headers = {"User-Agent": DEFAULT_USER_AGENT}
    host = (urlparse(url).hostname or "").lower()
    if "hdslb.com" in host or "bilibili.com" in host:
        headers["Referer"] = "https://www.bilibili.com/"
    elif "douyin" in host or "byteimg" in host:
        headers["Referer"] = "https://www.douyin.com/"
    elif "xhscdn" in host or "xiaohongshu" in host:
        headers["Referer"] = "https://www.xiaohongshu.com/"

    async with httpx.AsyncClient(follow_redirects=True, timeout=15.0, headers=headers) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        content = resp.content
        content_type = (resp.headers.get("content-type") or "").lower()

    ext = ".jpg"
    if "png" in content_type or url.lower().endswith(".png"):
        ext = ".png"
    elif "webp" in content_type or url.lower().endswith(".webp"):
        ext = ".webp"

    safe_title = sanitize_windows_filename(title, max_len=64)
    safe_id = sanitize_windows_filename(video_id, max_len=24)
    filename = f"{safe_title} [{safe_id}]_cover{ext}"
    target_path = DOWNLOADS_DIR / filename

    target_path.write_bytes(content)
    return {
        "filepath": str(target_path.resolve()),
        "filename": filename,
        "size": len(content),
        "size_text": format_bytes(len(content)) or "0 B",
    }
