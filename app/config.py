from __future__ import annotations

import os
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DOWNLOADS_DIR = BASE_DIR / "downloads"
COOKIES_FILE = BASE_DIR / "cookies.txt"
STATIC_DIR = BASE_DIR / "app" / "static"

DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

HOST = "127.0.0.1"
PORT = 8000

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

ALLOWED_BROWSERS = ("egolite", "firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium")


def find_egolite_profile() -> str | None:
    """Locate the active Ego Lite Chromium profile directory (preferring Citro Labs User Data)."""
    local_app = os.environ.get("LOCALAPPDATA")
    if not local_app:
        return None
    root = Path(local_app)

    # 1. Official Windows Ego Lite (Citro Labs\ego lite\User Data\Default or Profile N)
    citro_ud = root / "Citro Labs" / "ego lite" / "User Data"
    if citro_ud.is_dir():
        candidates: list[tuple[float, Path]] = []
        for sub in citro_ud.iterdir():
            if not sub.is_dir():
                continue
            for ck_rel in (Path("Network") / "Cookies", Path("Cookies")):
                ck_file = sub / ck_rel
                if ck_file.is_file():
                    candidates.append((ck_file.stat().st_mtime, sub))
                    break
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return str(candidates[0][1])

    # 2. Fallback legacy paths
    for rel in (
        Path("ego-lite-linux") / "profile" / "Default",
        Path("ego-lite") / "profile" / "Default",
        Path("ego-lite") / "User Data" / "Default",
    ):
        candidate = root / rel
        if candidate.is_dir():
            return str(candidate)
    return None


def resolve_browser_spec(browser: str | None) -> tuple[str, str | None]:
    """Map logical browser choice to yt-dlp (browser_name, profile_path)."""
    chosen = (browser or "").strip().lower()
    if chosen not in ALLOWED_BROWSERS:
        raise ValueError(f"不支持的浏览器类型: {browser or '未指定'}，可选: {', '.join(ALLOWED_BROWSERS)}")
    if chosen == "egolite":
        prof = find_egolite_profile()
        if not prof:
            raise ValueError("未检测到本地 Ego Lite 浏览器配置目录。")
        return ("chromium", prof)
    return (chosen, None)


def build_cookie_opts(cookie_mode: str = "auto", browser: str | None = None) -> dict[str, Any]:
    """Build yt-dlp cookie options based on selected mode and browser."""
    mode = (cookie_mode or "auto").strip().lower()

    if mode == "none":
        return {}

    if mode == "file":
        if not COOKIES_FILE.exists() or COOKIES_FILE.stat().st_size == 0:
            raise ValueError("已选择使用 cookies.txt，但未找到有效的 cookies.txt 文件，请先在 Cookie 配置中导入。")
        return {"cookiefile": str(COOKIES_FILE)}

    if mode == "browser":
        b_name, b_prof = resolve_browser_spec(browser)
        return {"cookiesfrombrowser": (b_name, b_prof) if b_prof else (b_name,)}

    # default: "auto" -> use cookies.txt if present and non-empty
    if COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 0:
        return {"cookiefile": str(COOKIES_FILE)}
    return {}
