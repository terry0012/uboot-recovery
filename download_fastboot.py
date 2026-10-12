#!/usr/bin/env python3
"""
Download the official fastboot binary into bins/ for standalone packaging.

Usage:
  python3 download_fastboot.py

Fetches Google's platform-tools for the current OS and extracts just the
fastboot binary. Run this before `python3 build.py` when you want the packaged
executable to flash USB devices without a system-wide fastboot install.
"""
import io
import os
import platform
import shutil
import stat
import sys
import urllib.request
import zipfile

URLS = {
    "windows": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
    "linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip",
    "darwin": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
}
BIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bins")


def main():
    system = platform.system().lower()
    if system not in URLS:
        sys.exit(f"不支持的平台: {system}")
    url = URLS[system]
    print(f"下载 {url} ...")
    with urllib.request.urlopen(url, timeout=120) as r:
        data = r.read()

    name = "fastboot.exe" if system == "windows" else "fastboot"
    os.makedirs(BIN_DIR, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        member = next((m for m in zf.namelist() if m.endswith("/" + name)), None)
        if not member:
            sys.exit("zip 中未找到 fastboot")
        with zf.open(member) as src, open(os.path.join(BIN_DIR, name), "wb") as dst:
            shutil.copyfileobj(src, dst)

    if system != "windows":
        p = os.path.join(BIN_DIR, name)
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"✓ fastboot 已就绪: {os.path.join(BIN_DIR, name)}")


if __name__ == "__main__":
    main()
