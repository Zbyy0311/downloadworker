from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import ipaddress
import json
from pathlib import Path
import platform
import subprocess
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
import httpx
from pydantic import BaseModel

from app.config import ALLOWED_BROWSERS, BASE_DIR, COOKIES_FILE, DEFAULT_USER_AGENT, DOWNLOADS_DIR, STATIC_DIR, resolve_browser_spec
from app.services.downloader import download_cover_image, download_manager
from app.services.env_check import check_environment, print_startup_banner, update_ytdlp
from app.services.extractor import classify_ytdlp_error, format_bytes, parse_video
from app.services.url_parser import extract_url_from_text, resolve_short_url


@asynccontextmanager
async def lifespan(_: FastAPI):
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    env_info = check_environment()
    print_startup_banner(env_info)
    yield


app = FastAPI(title="本地视频链接解析与下载工具", version="1.0.0", lifespan=lifespan)


class ParseRequest(BaseModel):
    text: str
    cookie_mode: str = "auto"
    browser: str | None = None


class DownloadRequest(BaseModel):
    url: str
    format_id: str = "best"
    format_label: str = ""
    title: str = "视频下载"
    cookie_mode: str = "auto"
    browser: str | None = None


class CoverDownloadRequest(BaseModel):
    url: str
    title: str = "cover"
    video_id: str = "image"


class CookieTextRequest(BaseModel):
    content: str
    merge: bool = True


class SyncBrowserCookiesRequest(BaseModel):
    browser: str = "egolite"
    merge: bool = True


class OpenFolderRequest(BaseModel):
    path: str | None = None


def _parse_netscape_lines(text: str) -> dict[tuple[str, str, str], str]:
    """Parse valid 7-column Netscape cookie lines keyed by (domain, path, name)."""
    records: dict[tuple[str, str, str], str] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#") and not line.startswith("#HttpOnly_"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        key = (parts[0].lower(), parts[2], parts[5])
        records[key] = "\t".join(parts[:7])
    return records


def _merge_netscape_cookies(existing_text: str, incoming_text: str) -> tuple[str, int]:
    """Merge incoming Netscape cookie lines into existing cookies.txt without losing other sites."""
    merged = _parse_netscape_lines(existing_text)
    incoming = _parse_netscape_lines(incoming_text)
    if not incoming:
        return incoming_text.replace("\r\n", "\n"), 0
    merged.update(incoming)
    header = "# Netscape HTTP Cookie File\n# Generated/Merged locally by VideoDrop\n\n"
    body = "\n".join(merged.values()) + "\n"
    return header + body, len(incoming)


def _cookiejar_to_netscape(jar: Any) -> tuple[str, int]:
    """Convert an http.cookiejar.CookieJar to Netscape cookies.txt text."""
    lines: list[str] = [
        "# Netscape HTTP Cookie File",
        "# Synced locally from browser by VideoDrop",
        "",
    ]
    count = 0
    for ck in jar:
        domain = ck.domain or ""
        if not domain:
            continue
        flag = "TRUE" if domain.startswith(".") else "FALSE"
        path = ck.path or "/"
        secure = "TRUE" if ck.secure else "FALSE"
        expires = str(int(ck.expires)) if ck.expires else "0"
        name = ck.name or ""
        value = ck.value or ""
        lines.append("\t".join((domain, flag, path, secure, expires, name, value)))
        count += 1
    return "\n".join(lines) + "\n", count


def _get_cookie_status() -> dict[str, Any]:
    if not COOKIES_FILE.exists():
        return {
            "exists": False,
            "size": 0,
            "size_text": "0 B",
            "updated_at": None,
            "line_count": 0,
            "domains": [],
        }

    stat = COOKIES_FILE.stat()
    content = COOKIES_FILE.read_text(encoding="utf-8", errors="replace")
    domains: set[str] = set()
    valid_lines = 0
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split("\t")
        if len(parts) >= 6:
            valid_lines += 1
            dom = parts[0].lstrip(".").lower()
            for key in ("bilibili.com", "douyin.com", "youtube.com", "xiaohongshu.com", "tiktok.com"):
                if key in dom:
                    domains.add(key)

    return {
        "exists": stat.st_size > 0,
        "size": stat.st_size,
        "size_text": format_bytes(stat.st_size) or "0 B",
        "updated_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "line_count": valid_lines,
        "domains": sorted(domains),
    }


@app.get("/")
async def index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Frontend file missing")
    return FileResponse(index_file)


@app.get("/favicon.ico")
async def favicon():
    icon_file = BASE_DIR / "launcher" / "videodrop.ico"
    if icon_file.exists():
        return FileResponse(icon_file, media_type="image/x-icon")
    return Response(status_code=204)


@app.get("/api/health")
async def health():
    env_info = check_environment()
    return {
        **env_info,
        "downloads_dir": str(DOWNLOADS_DIR.resolve()),
        "cookies": _get_cookie_status(),
    }


@app.post("/api/ytdlp/update")
async def api_update_ytdlp():
    return await update_ytdlp()


@app.get("/api/cookies/status")
async def cookies_status():
    return _get_cookie_status()


@app.post("/api/cookies/upload")
async def upload_cookies(
    request: Request,
    file: UploadFile | None = File(default=None),
    merge: bool = Form(default=True),
):
    content_text = ""
    should_merge = merge
    if file is not None:
        raw = await file.read()
        if len(raw) > 5 * 1024 * 1024:
            return JSONResponse(status_code=400, content={"error": {"message": "cookies.txt 文件过大（超过 5MB）"}})
        content_text = raw.decode("utf-8", errors="replace")
    else:
        try:
            body = await request.json()
            content_text = str(body.get("content") or "")
            if "merge" in body:
                should_merge = bool(body.get("merge"))
        except Exception:
            return JSONResponse(status_code=400, content={"error": {"message": "请上传 cookies.txt 文件或粘贴 Cookie 内容"}})

    if not content_text.strip():
        return JSONResponse(status_code=400, content={"error": {"message": "Cookie 内容不能为空"}})

    if should_merge and COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 0:
        existing_text = COOKIES_FILE.read_text(encoding="utf-8", errors="replace")
        final_text, imported_count = _merge_netscape_cookies(existing_text, content_text)
    else:
        final_text = content_text.replace("\r\n", "\n")
        imported_count = len(_parse_netscape_lines(final_text))

    COOKIES_FILE.write_text(final_text, encoding="utf-8")
    return {"success": True, "imported_count": imported_count, "cookies": _get_cookie_status()}


@app.post("/api/cookies/sync-browser")
async def sync_browser_cookies(req: SyncBrowserCookiesRequest):
    chosen = (req.browser or "").strip().lower()
    try:
        b_name, b_prof = resolve_browser_spec(chosen)
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"error": {"message": str(exc), "suggestion": f"可选: {', '.join(ALLOWED_BROWSERS)}"}},
        )

    def _extract() -> tuple[str, int]:
        import yt_dlp.cookies as ytdlp_cookies

        jar = ytdlp_cookies.extract_cookies_from_browser(b_name, profile=b_prof)
        return _cookiejar_to_netscape(jar)

    try:
        netscape_text, imported_count = await asyncio.to_thread(_extract)
    except Exception as exc:
        err_info = classify_ytdlp_error(exc, "other", "browser")
        if chosen == "egolite":
            raw_lower = str(exc).lower()
            if any(k in raw_lower for k in ("could not copy", "permission denied", "locked", "being used by another process")):
                err_info["message"] = "Ego Lite 正在运行，Windows 锁定了 Cookie 数据库"
                err_info["suggestion"] = "请先完全退出 Ego Lite 浏览器后再点击「立即同步」（同步后即可重新打开）；或在 Ego Lite 中安装扩展「Get cookies.txt LOCALLY」导出抖音 cookies.txt 上传（会自动与现有 B站 Cookie 合并）。"
            elif any(k in raw_lower for k in ("dpapi", "decrypt", "app-bound")):
                err_info["message"] = "Ego Lite 启用了系统 Cookie 加密，无法直接从磁盘解密"
                err_info["suggestion"] = "请在 Ego Lite 中安装 Chrome 扩展「Get cookies.txt LOCALLY」，在抖音网页版导出 cookies.txt 后在下方上传即可（支持多站点自动合并）。"
        return JSONResponse(status_code=400, content={"error": err_info})

    if req.merge and COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 0:
        existing_text = COOKIES_FILE.read_text(encoding="utf-8", errors="replace")
        final_text, _ = _merge_netscape_cookies(existing_text, netscape_text)
    else:
        final_text = netscape_text

    COOKIES_FILE.write_text(final_text, encoding="utf-8")
    return {"success": True, "imported_count": imported_count, "cookies": _get_cookie_status()}


@app.delete("/api/cookies")
async def delete_cookies():
    if COOKIES_FILE.exists():
        COOKIES_FILE.unlink()
    return {"success": True, "cookies": _get_cookie_status()}


@app.post("/api/parse")
async def api_parse(req: ParseRequest):
    try:
        extracted_url = extract_url_from_text(req.text)
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "INVALID_URL",
                    "message": str(exc),
                    "suggestion": "请粘贴包含 http/https 的完整分享链接或 App 分享文案。",
                    "detail": "",
                }
            },
        )

    resolved_url, was_redirected = await resolve_short_url(extracted_url)

    try:
        data = await parse_video(
            url=resolved_url,
            original_url=extracted_url,
            cookie_mode=req.cookie_mode,
            browser=req.browser,
        )
        data["was_redirected"] = was_redirected
        return data
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "COOKIE_CONFIG_ERROR",
                    "message": str(exc),
                    "suggestion": "请打开「Cookie 配置」检查文件或切换读取模式。",
                    "detail": "",
                }
            },
        )
    except RuntimeError as exc:
        err_payload = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {
            "code": "EXTRACT_FAILED",
            "message": "解析失败",
            "suggestion": "请稍后重试或检查 Cookie 配置。",
            "detail": str(exc),
        }
        return JSONResponse(status_code=400, content={"error": err_payload})
    except Exception as exc:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "EXTRACT_FAILED",
                    "message": "解析过程发生未知异常",
                    "suggestion": "请检查链接是否有效，或尝试更新 yt-dlp 内核。",
                    "detail": str(exc),
                }
            },
        )


def _is_safe_public_url(raw_url: str) -> bool:
    parsed = urlparse(raw_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    except ValueError:
        pass
    return True


@app.get("/api/proxy/image")
async def proxy_image(url: str = Query(..., min_length=8)):
    if not _is_safe_public_url(url):
        raise HTTPException(status_code=400, detail="Invalid image URL")

    headers = {"User-Agent": DEFAULT_USER_AGENT}
    host = (urlparse(url).hostname or "").lower()
    if "hdslb.com" in host or "bilibili.com" in host:
        headers["Referer"] = "https://www.bilibili.com/"
    elif "douyin" in host or "byteimg" in host:
        headers["Referer"] = "https://www.douyin.com/"
    elif "xhscdn" in host or "xiaohongshu" in host:
        headers["Referer"] = "https://www.xiaohongshu.com/"

    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=10.0, headers=headers) as client:
            resp = await client.get(url)
            resp.raise_for_status()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Image fetch failed: {exc}") from exc

    if len(resp.content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Image too large")

    content_type = resp.headers.get("content-type", "image/jpeg").split(";")[0].strip()
    if not content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="Not an image response")

    return Response(
        content=resp.content,
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.post("/api/download")
async def api_download(req: DownloadRequest):
    try:
        task = await download_manager.start_download(
            url=req.url,
            format_id=req.format_id,
            format_label=req.format_label,
            title=req.title,
            cookie_mode=req.cookie_mode,
            browser=req.browser,
        )
        return {"task_id": task.id, "task": task.to_dict()}
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "COOKIE_CONFIG_ERROR",
                    "message": str(exc),
                    "suggestion": "请检查 Cookie 配置后再开始下载。",
                    "detail": "",
                }
            },
        )


@app.post("/api/download/cover")
async def api_download_cover(req: CoverDownloadRequest):
    if not _is_safe_public_url(req.url):
        return JSONResponse(status_code=400, content={"error": {"message": "无效的封面图链接"}})
    try:
        result = await download_cover_image(req.url, req.title, req.video_id)
        return {"success": True, **result}
    except Exception as exc:
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "封面图下载失败", "detail": str(exc)}},
        )


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str):
    task = download_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task.to_dict()


@app.get("/api/tasks/{task_id}/events")
async def task_events(task_id: str):
    task = download_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    queue = download_manager.subscribe(task_id)
    if queue is None:
        raise HTTPException(status_code=404, detail="Task not found")

    async def event_generator():
        try:
            initial = task.to_dict()
            yield f"data: {json.dumps(initial, ensure_ascii=False)}\n\n"
            if initial["status"] in ("completed", "error"):
                return

            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    if payload.get("status") in ("completed", "error"):
                        break
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            download_manager.unsubscribe(task_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/downloads")
async def list_downloads():
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for p in DOWNLOADS_DIR.iterdir():
        if p.name == ".gitkeep" or not p.is_file():
            continue
        stat = p.stat()
        items.append(
            {
                "name": p.name,
                "path": str(p.resolve()),
                "size": stat.st_size,
                "size_text": format_bytes(stat.st_size) or "0 B",
                "mtime": stat.st_mtime,
                "mtime_text": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
            }
        )
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"downloads_dir": str(DOWNLOADS_DIR.resolve()), "files": items[:30]}


@app.post("/api/open-folder")
async def open_folder(req: OpenFolderRequest):
    downloads_root = DOWNLOADS_DIR.resolve()
    target = downloads_root

    if req.path:
        candidate = Path(req.path).resolve()
        try:
            candidate.relative_to(downloads_root)
        except ValueError:
            raise HTTPException(status_code=403, detail="Only paths inside downloads/ are allowed")
        if candidate.exists():
            target = candidate

    system_name = platform.system().lower()
    try:
        if "windows" in system_name:
            if target.is_file():
                subprocess.Popen(["explorer", "/select,", str(target)])
            else:
                subprocess.Popen(["explorer", str(target)])
        elif "darwin" in system_name:
            if target.is_file():
                subprocess.Popen(["open", "-R", str(target)])
            else:
                subprocess.Popen(["open", str(target)])
        else:
            folder = target.parent if target.is_file() else target
            subprocess.Popen(["xdg-open", str(folder)])
        return {"success": True, "opened": str(target)}
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": {"message": f"无法打开文件夹: {exc}"}})
