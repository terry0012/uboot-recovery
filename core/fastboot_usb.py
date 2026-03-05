#!/usr/bin/env python3
"""
USB Fastboot 封装
通过调用内置 fastboot 二进制实现 USB 设备烧录
"""
import os
import sys
import subprocess
import threading
from typing import Optional, Callable


class FastbootUSBError(Exception):
    pass


def get_fastboot_bin() -> str:
    """
    获取 fastboot 可执行文件路径。
    优先使用 bins/ 目录下的内置版本，回退到系统 PATH。
    """
    # PyInstaller 打包后的路径
    if hasattr(sys, "_MEIPASS"):
        base = sys._MEIPASS
    else:
        base = os.path.join(os.path.dirname(__file__), "..")

    bins_dir = os.path.join(base, "bins")

    if sys.platform == "win32":
        candidates = [
            os.path.join(bins_dir, "fastboot.exe"),
            "fastboot.exe",
            "fastboot",
        ]
    else:
        candidates = [
            os.path.join(bins_dir, "fastboot_linux"),
            os.path.join(bins_dir, "fastboot"),
            "fastboot",
        ]

    for path in candidates:
        if os.path.isfile(path):
            # 确保有执行权限（Linux）
            if sys.platform != "win32":
                os.chmod(path, 0o755)
            return path

    raise FastbootUSBError(
        "未找到 fastboot 工具。请将 fastboot 放入 bins/ 目录，或安装 android-tools-fastboot。"
    )


class FastbootUSBClient:
    """通过 fastboot 命令行工具操作 USB 设备"""

    def __init__(self, device_id: str, timeout: int = 30):
        self.device_id = device_id
        self.timeout = timeout
        self._bin = get_fastboot_bin()

    def _run(self, *args, timeout: Optional[int] = None) -> tuple[bool, str, str]:
        """执行 fastboot 命令，返回 (success, stdout, stderr)"""
        cmd = [self._bin, "-s", self.device_id] + list(args)
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
            )
            return result.returncode == 0, result.stdout, result.stderr
        except subprocess.TimeoutExpired:
            raise FastbootUSBError(f"命令超时: {' '.join(args)}")
        except FileNotFoundError:
            raise FastbootUSBError(f"fastboot 未找到: {self._bin}")

    def getvar(self, var: str) -> str:
        ok, out, err = self._run("getvar", var)
        # fastboot getvar 输出在 stderr
        combined = out + err
        for line in combined.splitlines():
            if var in line and ":" in line:
                return line.split(":", 1)[1].strip()
        return ""

    def flash_file(
        self,
        partition: str,
        filepath: str,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> str:
        """
        烧录文件到分区。
        progress_cb(sent_bytes, total_bytes) — fastboot 命令行不提供字节级进度，
        此处在子线程中模拟阶段性进度（0% → 50% 传输 → 100% 完成）。
        """
        file_size = os.path.getsize(filepath)

        # 用线程模拟进度（传输阶段）
        stop_event = threading.Event()

        def _fake_progress():
            sent = 0
            while not stop_event.is_set() and sent < file_size:
                time_step = 0.3
                sent = min(sent + file_size // 20, int(file_size * 0.9))
                if progress_cb:
                    progress_cb(sent, file_size)
                stop_event.wait(time_step)

        if progress_cb:
            t = threading.Thread(target=_fake_progress, daemon=True)
            t.start()

        try:
            ok, out, err = self._run("flash", partition, filepath, timeout=300)
        finally:
            stop_event.set()

        if progress_cb:
            progress_cb(file_size, file_size)

        if not ok:
            raise FastbootUSBError(f"flash:{partition} 失败: {err.strip()}")
        return (out + err).strip()

    def reboot(self) -> None:
        self._run("reboot", timeout=10)

    def get_all_vars(self) -> dict:
        ok, out, err = self._run("getvar", "all")
        result = {}
        for line in (out + err).splitlines():
            if ":" in line:
                k, _, v = line.partition(":")
                result[k.strip()] = v.strip()
        return result


def list_usb_devices(fastboot_bin: Optional[str] = None) -> list[dict]:
    """
    扫描 USB Fastboot 设备，返回设备列表。
    每项: {"id": "...", "type": "usb"}
    """
    try:
        bin_path = fastboot_bin or get_fastboot_bin()
    except FastbootUSBError:
        return []

    try:
        result = subprocess.run(
            [bin_path, "devices"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        devices = []
        for line in result.stdout.splitlines():
            if "\t" in line:
                dev_id = line.split("\t")[0].strip()
                if dev_id:
                    devices.append({"id": dev_id, "type": "usb"})
        return devices
    except Exception:
        return []
