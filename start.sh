#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

echo "=================================================="
echo "  VideoDrop - 本地视频链接解析与下载工具"
echo "=================================================="

PYTHON_BIN="python3"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  PYTHON_BIN="python"
fi
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "[错误] 未检测到 Python3，请先安装 Python 3.10+。"
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/3] 正在创建独立虚拟环境 .venv ..."
  "$PYTHON_BIN" -m venv .venv
fi

if ! .venv/bin/python -c "import fastapi, uvicorn, yt_dlp, httpx, multipart" >/dev/null 2>&1; then
  echo "[2/3] 正在安装/同步依赖到 .venv ..."
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
else
  echo "[2/3] 依赖检查通过 (.venv)"
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "[警告] 未检测到 FFmpeg，音视频合并与 MP3 提取将受限。"
  echo "       macOS: brew install ffmpeg | Ubuntu/Debian: sudo apt install ffmpeg"
fi

echo "[3/3] 正在启动本地服务 http://127.0.0.1:8000 ..."
(
  for _ in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:8000/api/health" >/dev/null 2>&1; then
      if command -v open >/dev/null 2>&1; then
        open "http://127.0.0.1:8000"
      elif command -v xdg-open >/dev/null 2>&1; then
        xdg-open "http://127.0.0.1:8000"
      fi
      break
    fi
    sleep 0.5
  done
) &

exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
