from __future__ import annotations

import math
from pathlib import Path
import struct
import subprocess
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
LAUNCHER_DIR = Path(__file__).resolve().parent
ICON_PATH = LAUNCHER_DIR / "videodrop.ico"
CS_PATH = LAUNCHER_DIR / "VideoDropLauncher.cs"
EXE_PATH = ROOT_DIR / "VideoDrop.exe"


def _render_icon_rgba(size: int) -> bytes:
    """Render an indigo rounded square with a white download arrow in top-down RGBA."""
    buf = bytearray(size * size * 4)
    radius = size * 0.22
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0

    for y in range(size):
        for x in range(size):
            # Signed distance to rounded rectangle
            dx = max(abs(x - cx) - (size / 2.0 - radius), 0.0)
            dy = max(abs(y - cy) - (size / 2.0 - radius), 0.0)
            dist = math.hypot(dx, dy) - radius

            if dist > 0.75:
                continue

            alpha = 255
            if dist > -0.75:
                alpha = int(max(0.0, min(1.0, 0.75 - dist)) * 255)

            # Vertical gradient from indigo-500 (#6366f1) to violet-600 (#7c3aed)
            t = y / max(1.0, float(size - 1))
            r = int(99 * (1 - t) + 109 * t)
            g = int(102 * (1 - t) + 40 * t)
            b = int(241 * (1 - t) + 217 * t)

            # Normalized coordinates [0..1]
            nx = (x + 0.5) / size
            ny = (y + 0.5) / size

            is_white = False
            # Vertical shaft of arrow
            if 0.43 <= nx <= 0.57 and 0.22 <= ny <= 0.56:
                is_white = True
            # Arrowhead triangle pointing down
            if 0.48 <= ny <= 0.70:
                half_w = (0.70 - ny) * 1.15
                if abs(nx - 0.50) <= half_w:
                    is_white = True
            # Bottom tray bar
            if 0.26 <= nx <= 0.74 and 0.75 <= ny <= 0.83:
                is_white = True

            if is_white:
                r, g, b = 255, 255, 255

            idx = (y * size + x) * 4
            buf[idx : idx + 4] = bytes((b, g, r, alpha))  # BGRA

    return bytes(buf)


def _build_ico_entry(size: int) -> bytes:
    bgra = _render_icon_rgba(size)
    # ICO DIB rows are stored bottom-up
    row_bytes = size * 4
    pixel_rows = b"".join(bgra[y * row_bytes : (y + 1) * row_bytes] for y in range(size - 1, -1, -1))
    # AND mask: 1 bit per pixel, padded to 4-byte boundary per row
    and_stride = ((size + 31) // 32) * 4
    and_mask = b"\x00" * (and_stride * size)

    # BITMAPINFOHEADER (40 bytes): height is doubled (XOR + AND)
    bih = struct.pack(
        "<IIIHHIIIIII",
        40,
        size,
        size * 2,
        1,
        32,
        0,
        len(pixel_rows) + len(and_mask),
        0,
        0,
        0,
        0,
    )
    return bih + pixel_rows + and_mask


def generate_ico(path: Path) -> None:
    sizes = (16, 32, 48)
    images = [_build_ico_entry(s) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))

    offset = 6 + 16 * len(sizes)
    dir_entries = []
    for s, img in zip(sizes, images):
        w = s if s < 256 else 0
        h = s if s < 256 else 0
        dir_entries.append(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(img), offset))
        offset += len(img)

    path.write_bytes(header + b"".join(dir_entries) + b"".join(images))


def find_csc() -> Path:
    candidates = [
        Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
        Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
    ]
    for c in candidates:
        if c.exists():
            return c
    raise FileNotFoundError("未找到 .NET Framework 4.x 编译器 csc.exe")


def main() -> int:
    generate_ico(ICON_PATH)
    csc = find_csc()
    cmd = [
        str(csc),
        "/nologo",
        "/target:winexe",
        "/optimize+",
        "/utf8output",
        f"/win32icon:{ICON_PATH}",
        "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll",
        f"/out:{EXE_PATH}",
        str(CS_PATH),
    ]
    print("Compiling:", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.stdout:
        print(proc.stdout.strip())
    if proc.stderr:
        print(proc.stderr.strip())
    if proc.returncode != 0:
        return proc.returncode

    print(f"Built {EXE_PATH} ({EXE_PATH.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
