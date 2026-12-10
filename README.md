# VideoDrop · 轻量级本地视频链接解析与下载工具

纯本地运行的视频链接解析与下载工作台，基于 **FastAPI + yt-dlp + FFmpeg**，前端为单文件 HTML + Tailwind CSS（无需 Node.js 构建），支持解析并下载 **Bilibili、抖音、YouTube、小红书** 等主流平台视频、音频与封面图。

## 核心特性

- **智能文案清洗与短链还原**：直接粘贴手机 App 复制的带文字分享口令（如 `5.82 复制打开抖音... https://v.douyin.com/xxxx/`），自动正则提取 URL 并追踪短链重定向。
- **元数据预览与多格式选择**：展示封面（内置防盗链代理）、标题、作者、时长及去重后的清晰度选项（优先 H.264 + AAC 封装为 `.mp4`，兼容 Windows 播放器与常见剪辑软件）。
- **音视频合并与纯音频提取**：自动调用 `FFmpeg` 合并 Bilibili / YouTube 分离流，支持提取 `MP3`、`M4A` 与原画封面图。
- **SSE 实时进度反馈**：后台线程池执行解析与下载，不阻塞主事件循环；前端实时显示进度条、下载速度、剩余时间及保存路径，并提供「打开所在文件夹」按钮。
- **Cookie 配置与内核热更新**：支持导入/粘贴 `cookies.txt` 或直接从浏览器读取 Cookie，并提供页面「更新 yt-dlp」按钮。
- **Bilibili 下载稳定性**：优先使用接口返回的常规 CDN，连接失败时切换备用节点并断点续传；检查失效登录态，避免错误地只返回低清格式。保存文件名包含完整视频 ID 和画质，防止不同画质相互误判为已下载。

## 快速开始

### 1. 前置环境

- **Python 3.10+**
- **FFmpeg**（用于合并高画质音视频与提取 MP3）：
  - Windows：`winget install Gyan.FFmpeg`
  - macOS：`brew install ffmpeg`
  - Ubuntu/Debian：`sudo apt install ffmpeg`

### 2. 一键启动

- **Windows（推荐无黑框托盘版）**：直接双击项目根目录的 `VideoDrop.exe`
  - 静默启动服务并自动打开浏览器，支持重复双击防冲突（已运行时直接唤起网页）。
  - 右下角系统托盘右键菜单提供：**打开网页界面**、**打开下载目录**、**重启服务（更新 yt-dlp 后使用）**、**查看运行日志**、**彻底退出**。
  - 如需重新编译启动器，运行：`.venv\Scripts\python.exe launcher\build_exe.py`。
- **Windows（命令行调试版）**：双击运行 [`start.bat`](start.bat)
- **macOS / Linux**：执行 `chmod +x start.sh && ./start.sh`

启动脚本会自动创建项目内独立虚拟环境 `.venv`、安装 `requirements.txt` 依赖，并在服务就绪后自动打开 `http://127.0.0.1:8000`。

## Cookie 配置说明（抖音 / B站高画质必看）

- 抖音、B站 1080P+ 及小红书部分链接依赖登录态 Cookie。
- **Windows 强烈推荐使用 `cookies.txt`**：
  1. 在 Chrome / Edge 安装扩展 **Get cookies.txt LOCALLY**。
  2. 登录对应视频网站后导出 `cookies.txt`。
  3. 点击页面右上角「Cookie 配置」上传文件或粘贴文本（仅保存于本地项目根目录 [`cookies.txt`](cookies.txt)，不会上传至任何第三方）。
- 新版 Windows Chrome/Edge（v127+）启用了 App-Bound 加密，直接从浏览器读取可能失败，此时切回 `cookies.txt` 即可。

## 目录结构

```text
downloadworker/
├── app/
│   ├── main.py              # FastAPI 入口与 API 路由
│   ├── config.py            # 路径与 Cookie 配置
│   ├── services/
│   │   ├── env_check.py     # FFmpeg / yt-dlp 环境检测与升级
│   │   ├── url_parser.py    # 分享文案提取与短链重定向
│   │   ├── extractor.py     # yt-dlp 异步线程池解析与异常翻译
│   │   └── downloader.py    # 下载任务管理、SSE 推送与封面下载
│   └── static/
│       └── index.html       # 单文件前端页面（支持深色模式）
├── downloads/               # 默认视频/音频/封面保存目录
├── requirements.txt         # Python 依赖
├── start.bat                # Windows 一键启动脚本
├── start.sh                 # macOS / Linux 一键启动脚本
└── README.md
```
