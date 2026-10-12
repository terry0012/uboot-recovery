#!/usr/bin/env python3
"""
Mock Fastboot TCP 服务端 v2
模拟 U-Boot Fastboot 设备（AOSP TCP Protocol v1 帧格式），用于测试烧录流程。

用法:
  python mock_fastboot.py [port] [--serial SERIAL] [--product PRODUCT]
  python mock_fastboot.py 5554
  python mock_fastboot.py 5554 --serial MYBOARD-001 --product MyBoard

Wire format: see core/fastboot_tcp.py. The download data phase is raw stream
bytes after the DATA response (same interpretation as the client).
"""
import socket
import threading
import time
import os
import argparse
import struct

FLASHED_DIR = "flashed_images"


class MockFastbootSession:
    """单个客户端连接的会话状态"""

    def __init__(self, conn: socket.socket, addr, device: "MockFastbootDevice"):
        self.conn = conn
        self.addr = addr
        self.device = device
        self.download_buf = b""

    # ── 低层收发（[8字节大端长度][payload] 帧） ──────────

    def _send(self, status: str, message: str = ""):
        payload = f"{status}{message}".encode()
        self.conn.sendall(struct.pack(">Q", len(payload)) + payload)
        print(f"  → {status}{message[:60]}")

    def _recv_exactly(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self.conn.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("client disconnected")
            buf.extend(chunk)
        return bytes(buf)

    def _recv_frame(self) -> str:
        (length,) = struct.unpack(">Q", self._recv_exactly(8))
        if length > 4096:
            raise ConnectionError(f"frame too large: {length}")
        return self._recv_exactly(length).decode(errors="ignore") if length else ""

    def _handshake(self):
        # Both sides send a bare 4-byte "FBxx"; malformed -> disconnect.
        peer = self._recv_exactly(4)
        if peer[:2] != b"FB" or not peer[2:].isdigit():
            raise ConnectionError(f"bad handshake: {peer!r}")
        self.conn.sendall(b"FB01")

    # ── 命令处理 ──────────────────────────────────

    def handle(self):
        self.conn.settimeout(120)
        print(f"[+] 连接来自 {self.addr}")
        try:
            self._handshake()
            while True:
                cmd = self._recv_frame()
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
        if cmd.startswith("getvar:"):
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
            self._send("FAIL", "Unknown command")

    def _cmd_getvar(self, var: str):
        d = self.device
        table = {
            "product":           d.product,
            "serialno":          d.serial,
            "MAC":               d.mac,
            "version":           "0.4",
            "version-bootloader": "u-boot-2023.10",
            "max-download-size": "0x10000000",
            "partition-size:uboot":   "0x200000",
            "partition-size:boot":    "0x800000",
            "partition-size:system":  "0x40000000",
            "partition-size:recovery":"0x1000000",
            "partition-size:userdata":"0x100000000",
        }
        for k, v in self.device.partition_sizes.items():
            table[f"partition-size:{k}"] = v if isinstance(v, str) else hex(v)
        if var == "all":
            for k, v in table.items():
                self._send("INFO", f"{k}: {v}")
            self._send("OKAY")
        elif var in table:
            self._send("OKAY", table[var])
        else:
            # Spec: unknown variables must answer FAIL.
            self._send("FAIL", "Unknown variable")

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
        if partition in self.device.drop_partitions:
            print(f"  [注入] {partition} 烧录中断连")
            self.conn.close()
            raise ConnectionError("injected disconnect")
        if partition in self.device.fail_partitions:
            print(f"  [注入] {partition} 烧录失败")
            self._send("FAIL", "simulated failure")
            return
        data = self.download_buf
        size = len(data)
        print(f"  [烧录] {partition} — {size} 字节，模拟写入中…")
        # 模拟烧录延迟（每 MB 约 20ms，可被 flash_delay 覆盖）
        delay = self.device.flash_delay
        if delay is None:
            delay = max(0.1, size / 1_000_000 * 0.02)
        time.sleep(delay)
        os.makedirs(FLASHED_DIR, exist_ok=True)
        out = os.path.join(FLASHED_DIR, f"{partition}.img")
        with open(out, "wb") as f:
            f.write(data)
        self.device.partitions[partition] = size
        self.download_buf = b""
        print(f"  [烧录] ✓ {partition} 完成 → {out}")
        # Spec example session: INFO progress frames before final OKAY.
        self._send("INFO", "erasing flash")
        self._send("INFO", "writing flash")
        self._send("OKAY")


class MockFastbootDevice:
    """Mock Fastboot TCP 设备"""

    def __init__(self, host="127.0.0.1", port=5554,
                 product="MockBoard", serial="MOCK-001",
                 fail_partitions=None, drop_partitions=None, flash_delay=None,
                 mac="aa:bb:cc:dd:ee:ff", partition_sizes=None):
        self.host = host
        self.port = port
        self.product = product
        self.serial = serial
        self.mac = mac
        self.partition_sizes = dict(partition_sizes or {})
        self.partitions: dict = {}
        # Failure injection for tests: FAIL response / mid-flash disconnect /
        # fixed flash duration (slow steps make cancel tests deterministic).
        self.fail_partitions = set(fail_partitions or ())
        self.drop_partitions = set(drop_partitions or ())
        self.flash_delay = flash_delay
        self._running = False
        self.listening = False

    def start(self):
        self._running = True
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(8)
        srv.settimeout(1.0)
        # port=0 lets the OS pick a free port (used by tests).
        self.port = srv.getsockname()[1]

        # 写入 running 文件供外部检测
        running_file = os.path.join(os.path.dirname(__file__), "mock_fastboot.running")
        with open(running_file, "w") as f:
            f.write(f"{self.host}:{self.port}\n")
        self.listening = True

        print("=" * 60)
        print("  Mock Fastboot TCP 设备已启动")
        print(f"  监听: {self.host}:{self.port}")
        print(f"  产品: {self.product}   序列号: {self.serial}")
        print("=" * 60)
        print("\n  扫描命令: GET http://localhost:8080/api/scan")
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
            self.listening = False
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
    parser.add_argument("--fail-partition", action="append", default=[],
                        help="注入失败的分区（返回 FAIL），可重复")
    parser.add_argument("--drop-partition", action="append", default=[],
                        help="注入烧录中断连的分区，可重复")
    parser.add_argument("--flash-delay", type=float, default=None,
                        help="固定每个分区的烧录耗时（秒）")
    args = parser.parse_args()

    device = MockFastbootDevice(
        host=args.host,
        port=args.port,
        product=args.product,
        serial=args.serial,
        fail_partitions=args.fail_partition,
        drop_partitions=args.drop_partition,
        flash_delay=args.flash_delay,
    )
    device.start()
