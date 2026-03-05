#!/usr/bin/env python3
"""
Mock Fastboot TCP 服务端 v2
模拟 U-Boot Fastboot 设备，用于测试烧录流程。

用法:
  python mock_fastboot.py [port] [--serial SERIAL] [--product PRODUCT]
  python mock_fastboot.py 5554
  python mock_fastboot.py 5554 --serial MYBOARD-001 --product MyBoard
"""
import socket
import threading
import time
import os
import sys
import argparse

FLASHED_DIR = "flashed_images"


class MockFastbootSession:
    """单个客户端连接的会话状态"""

    def __init__(self, conn: socket.socket, addr, device: "MockFastbootDevice"):
        self.conn = conn
        self.addr = addr
        self.device = device
        self.download_buf = b""

    # ── 低层收发 ──────────────────────────────────

    def _send(self, status: str, message: str = ""):
        """发送 Fastboot 响应帧（以 \\n 结尾，客户端可立即读取）"""
        payload = f"{status}{message}\n".encode()
        total = 0
        while total < len(payload):
            n = self.conn.send(payload[total:])
            if n == 0:
                raise ConnectionError("socket broken")
            total += n
        print(f"  → {status}{message[:60]}")

    def _recv_line(self) -> str:
        """读取一行命令（以 \\n 结尾）"""
        buf = b""
        while True:
            ch = self.conn.recv(1)
            if not ch:
                raise ConnectionError("client disconnected")
            if ch == b"\n":
                return buf.decode(errors="ignore").strip()
            buf += ch

    # ── 命令处理 ──────────────────────────────────

    def handle(self):
        self.conn.settimeout(120)
        print(f"[+] 连接来自 {self.addr}")
        try:
            while True:
                cmd = self._recv_line()
                if not cmd:
                    continue
                print(f"  ← {cmd}")
                self._dispatch(cmd)
        except (ConnectionError, OSError):
            pass
        finally:
            self.conn.close()
            print(f"[-] 断开 {self.addr}")

    def _dispatch(self, cmd: str):
        if cmd.startswith("FB"):          # 握手
            self._send("OKAY")
        elif cmd.startswith("getvar:"):
            self._cmd_getvar(cmd[7:])
        elif cmd.startswith("download:"):
            self._cmd_download(cmd[9:])
        elif cmd.startswith("flash:"):
            self._cmd_flash(cmd[6:])
        elif cmd in ("reboot", "reboot-bootloader", "continue"):
            print(f"  [设备] 执行: {cmd}")
            self._send("OKAY")
        else:
            print(f"  [警告] 未知命令: {cmd}")
            self._send("OKAY")

    def _cmd_getvar(self, var: str):
        d = self.device
        table = {
            "product":           d.product,
            "serialno":          d.serial,
            "version":           "0.4",
            "version-bootloader": "u-boot-2023.10",
            "max-download-size": "0x10000000",
            "partition-size:uboot":   "0x200000",
            "partition-size:boot":    "0x800000",
            "partition-size:system":  "0x40000000",
            "partition-size:recovery":"0x1000000",
            "partition-size:userdata":"0x100000000",
        }
        if var == "all":
            for k, v in table.items():
                self._send("INFO", f"{k}: {v}")
            self._send("OKAY")
        else:
            self._send("OKAY", table.get(var, ""))

    def _cmd_download(self, size_hex: str):
        size = int(size_hex, 16)
        self._send("DATA", size_hex)
        received = 0
        chunks = []
        while received < size:
            want = min(65536, size - received)
            chunk = self.conn.recv(want)
            if not chunk:
                break
            chunks.append(chunk)
            received += len(chunk)
            pct = received * 100 // size
            if pct % 10 == 0:
                print(f"  [下载] {received}/{size} ({pct}%)", end="\r")
        print()
        self.download_buf = b"".join(chunks)
        print(f"  [下载] 完成 {received} 字节")
        self._send("OKAY")

    def _cmd_flash(self, partition: str):
        data = self.download_buf
        size = len(data)
        print(f"  [烧录] {partition} — {size} 字节，模拟写入中…")
        # 模拟烧录延迟（每 MB 约 20ms）
        delay = max(0.1, size / 1_000_000 * 0.02)
        time.sleep(delay)
        os.makedirs(FLASHED_DIR, exist_ok=True)
        out = os.path.join(FLASHED_DIR, f"{partition}.img")
        with open(out, "wb") as f:
            f.write(data)
        self.device.partitions[partition] = size
        self.download_buf = b""
        print(f"  [烧录] ✓ {partition} 完成 → {out}")
        self._send("OKAY")


class MockFastbootDevice:
    """Mock Fastboot TCP 设备"""

    def __init__(self, host="127.0.0.1", port=5554,
                 product="MockBoard", serial="MOCK-001"):
        self.host = host
        self.port = port
        self.product = product
        self.serial = serial
        self.partitions: dict = {}
        self._running = False

    def start(self):
        self._running = True
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(8)
        srv.settimeout(1.0)

        # 写入 running 文件供外部检测
        running_file = os.path.join(os.path.dirname(__file__), "mock_fastboot.running")
        with open(running_file, "w") as f:
            f.write(f"{self.host}:{self.port}\n")

        print("=" * 60)
        print(f"  Mock Fastboot TCP 设备已启动")
        print(f"  监听: {self.host}:{self.port}")
        print(f"  产品: {self.product}   序列号: {self.serial}")
        print("=" * 60)
        print(f"\n  扫描命令: GET http://localhost:8080/api/scan")
        print(f"  或直接:   fastboot -s tcp:{self.host}:{self.port} getvar product")
        print("\n  按 Ctrl+C 停止\n")

        try:
            while self._running:
                try:
                    conn, addr = srv.accept()
                except socket.timeout:
                    continue
                session = MockFastbootSession(conn, addr, self)
                t = threading.Thread(target=session.handle, daemon=True)
                t.start()
        except KeyboardInterrupt:
            print("\n正在停止…")
        finally:
            srv.close()
            self._running = False
            try:
                os.remove(running_file)
            except OSError:
                pass
            print("已停止。")
            if self.partitions:
                print("\n已烧录分区:")
                for p, sz in self.partitions.items():
                    print(f"  {p}: {sz} 字节")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mock Fastboot TCP 设备")
    parser.add_argument("port", nargs="?", type=int, default=5554, help="监听端口 (默认 5554)")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址 (默认 127.0.0.1)")
    parser.add_argument("--serial", default="MOCK-001", help="设备序列号")
    parser.add_argument("--product", default="MockBoard", help="产品名称")
    args = parser.parse_args()

    device = MockFastbootDevice(
        host=args.host,
        port=args.port,
        product=args.product,
        serial=args.serial,
    )
    device.start()

