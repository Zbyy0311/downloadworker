from __future__ import annotations

import asyncio
import platform
import shutil
import subprocess
import sys
from typing import Any


def _get_ffmpeg_info() -> dict[str, Any]:
    path = shutil.which("ffmpeg")
    if not path:
        return {
            "installed": False,
            "path": None,
            "version": None,
            "install_guide": {
                "windows": "winget install Gyan.FFmpeg",
                "macos": "brew install ffmpeg",
                "linux": "sudo apt install ffmpeg",
            },
        }

    version_str = "installed"
    try:
        proc = subprocess.run(
            [path, "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode == 0 and proc.stdout:
            first_line = proc.stdout.splitlines()[0].strip()
            version_str = first_line
    except Exception:
        pass

    return {
        "installed": True,
        "path": path,
        "version": version_str,
        "install_guide": {
            "windows": "winget install Gyan.FFmpeg",
            "macos": "brew install ffmpeg",
            "linux": "sudo apt install ffmpeg",
        },
    }


def _get_ytdlp_info() -> dict[str, Any]:
    cli_path = shutil.which("yt-dlp")
    try:
        import yt_dlp

        version = getattr(yt_dlp.version, "__version__", "unknown")
        return {
            "installed": True,
            "version": version,
            "cli_path": cli_path,
            "install_guide": "pip install -U yt-dlp",
        }
    except ImportError:
        return {
            "installed": False,
            "version": None,
            "cli_path": cli_path,
            "install_guide": "pip install -U yt-dlp",
        }


def check_environment() -> dict[str, Any]:
    """Detect FFmpeg, yt-dlp, Python, and OS environment details."""
    ffmpeg_info = _get_ffmpeg_info()
    ytdlp_info = _get_ytdlp_info()
    return {
        "os": platform.system(),
        "os_release": platform.release(),
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "ffmpeg": ffmpeg_info,
        "yt_dlp": ytdlp_info,
        "all_ready": bool(ffmpeg_info["installed"] and ytdlp_info["installed"]),
    }


def print_startup_banner(env_info: dict[str, Any]) -> None:
    """Print environment diagnostics and missing dependency instructions at startup."""
    ff = env_info["ffmpeg"]
    yd = env_info["yt_dlp"]
    print("=" * 60)
    print("  Video Downloader Local Service - 环境自检")
    print("=" * 60)
    print(f"  Python  : {env_info['python_version']} ({env_info['os']})")
    if yd["installed"]:
        print(f"  yt-dlp  : [OK] {yd['version']}")
    else:
        print("  yt-dlp  : [MISSING] 未检测到 yt-dlp")
        print("            请运行: pip install -U yt-dlp")

    if ff["installed"]:
        print(f"  FFmpeg  : [OK] {ff['version']}")
    else:
        print("  FFmpeg  : [MISSING] 未检测到 FFmpeg（音视频合并与 MP3 提取需要它）")
        os_name = env_info["os"].lower()
        if "windows" in os_name:
            print("            Windows 安装命令: winget install Gyan.FFmpeg")
        elif "darwin" in os_name:
            print("            macOS 安装命令: brew install ffmpeg")
        else:
            print("            Linux 安装命令: sudo apt install ffmpeg")
        print("            安装完成后请重启终端或本服务使 PATH 生效。")
    print("=" * 60)


async def update_ytdlp() -> dict[str, Any]:
    """Upgrade yt-dlp via pip without blocking the FastAPI event loop."""
    old_version: str | None = None
    try:
        import yt_dlp

        old_version = getattr(yt_dlp.version, "__version__", None)
    except ImportError:
        pass

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "pip",
        "install",
        "-U",
        "yt-dlp",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdout_bytes, _ = await proc.communicate()
    output = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""

    if proc.returncode != 0:
        return {
            "success": False,
            "old_version": old_version,
            "new_version": old_version,
            "updated": False,
            "restart_required": False,
            "message": "yt-dlp 更新失败，请检查网络连接或 pip 配置。",
            "output": output[-1500:],
        }

    # Query newly installed version in a fresh subprocess so we see the on-disk version
    ver_proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import yt_dlp; print(yt_dlp.version.__version__)",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    ver_out, _ = await ver_proc.communicate()
    new_version = ver_out.decode("utf-8", errors="replace").strip() or old_version

    updated = bool(new_version and old_version != new_version)
    if updated:
        msg = f"yt-dlp 已从 {old_version or '未安装'} 升级至 {new_version}，重启服务后生效。"
    else:
        msg = f"当前 yt-dlp 已是最新版本 ({new_version or old_version})。"

    return {
        "success": True,
        "old_version": old_version,
        "new_version": new_version,
        "updated": updated,
        "restart_required": updated,
        "message": msg,
        "output": output[-1500:],
    }
