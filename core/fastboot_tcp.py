#!/usr/bin/env python3
"""
Fastboot TCP client implementing the AOSP "TCP Protocol v1" transport.

Spec: platform/system/core/fastboot/README.md (fastboot protocol v0.4)

Wire format after connect:
  1. Both sides send exactly 4 ASCII bytes "FB" + 2-digit version ("FB01").
     The negotiated version is the minimum of both; a malformed handshake
     means disconnect immediately.
  2. Every fastboot packet is framed as [8-byte big-endian length][payload].
     Commands are ASCII strings, at most 4096 bytes.
  3. A response frame is at most 256 bytes: 4-byte status (OKAY/FAIL/DATA/
     INFO/TEXT) followed by an ASCII message. INFO/TEXT frames may repeat;
     OKAY/FAIL terminates a command. "DATA" + 8 hex digits announces the
     data phase size.

Spec gap: the document frames "fastboot packets" only and does not define how
the download data phase travels over TCP. We treat it as raw stream bytes of
exactly the announced length (unframed), followed by a framed OKAY/FAIL.
mock_fastboot.py implements the same interpretation.
"""
import io
import os
import socket
import struct


class FastbootError(Exception):
    pass


class FastbootTCPClient:
    CHUNK_SIZE = 65536  # data-phase send chunk
    MAX_FRAME = 4096    # spec: commands <= 4096 bytes; guard incoming frames
    HANDSHAKE = b"FB01"

    def __init__(self, host: str, port: int, timeout: int = 30):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def connect(self):
        """Open the TCP connection and complete the FB01 handshake."""
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.settimeout(self.timeout)
        try:
            self._sock.connect((self.host, self.port))
        except OSError as e:
            self._sock = None
            raise FastbootError(f"连接失败 {self.host}:{self.port} — {e}") from e

        try:
            self._handshake()
        except Exception:
            self.disconnect()
            raise

    def _handshake(self):
        self._send_raw(self.HANDSHAKE)
        peer = self._recv_exactly(4)
        if peer[:2] != b"FB" or not peer[2:].isdigit():
            raise FastbootError(f"握手失败: 非法握手报文 {peer!r}")
        negotiated = min(int(self.HANDSHAKE[2:]), int(peer[2:]))
        if negotiated < 1:
            raise FastbootError(f"握手失败: 协议版本过低 {peer!r}")

    def disconnect(self):
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *_):
        self.disconnect()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def getvar(self, var: str) -> str:
        """Read one device variable; raises FastbootError if unknown."""
        self._send_cmd(f"getvar:{var}")
        while True:
            status, msg = self._recv_response()
            if status == "INFO":
                continue
            if status == "OKAY":
                return msg
            raise FastbootError(f"getvar:{var} 失败: {status}{msg}")

    def download(self, data: bytes, progress_cb=None) -> None:
        """
        Stage data on the device (download command + data phase).

        progress_cb(sent_bytes, total_bytes) is optional.
        """
        self.download_stream(io.BytesIO(data), len(data), progress_cb=progress_cb)

    def download_stream(self, stream, size: int, progress_cb=None) -> None:
        """
        Stage `size` bytes read from a file-like `stream` (constant memory).

        progress_cb(sent_bytes, total_bytes) is optional.
        """
        self._send_cmd(f"download:{size:08x}")

        while True:
            status, msg = self._recv_response()
            if status == "INFO":
                continue
            break
        if status != "DATA":
            raise FastbootError(f"download 准备失败: {status}{msg}")
        try:
            announced = int(msg, 16)
        except ValueError as e:
            raise FastbootError(f"download 响应长度非法: {msg!r}") from e
        if announced != size:
            raise FastbootError(f"download 长度不一致: 设备接受 {announced}，请求 {size}")

        # Data phase: raw stream bytes, exactly `size` (see module docstring).
        sent = 0
        while sent < size:
            chunk = stream.read(min(self.CHUNK_SIZE, size - sent))
            if not chunk:
                raise FastbootError(f"数据流提前结束: {sent}/{size}")
            self._send_raw(chunk)
            sent += len(chunk)
            if progress_cb:
                progress_cb(sent, size)

        while True:
            status, msg = self._recv_response()
            if status == "INFO":
                continue
            break
        if status != "OKAY":
            raise FastbootError(f"download 数据传输失败: {status}{msg}")

    def flash(self, partition: str) -> str:
        """Flash the staged data to a partition; returns the device message."""
        self._send_cmd(f"flash:{partition}")
        # Flashing can take long; temporarily raise the socket timeout.
        old_timeout = self._sock.gettimeout()
        self._sock.settimeout(300)
        try:
            info_msg = ""
            while True:
                status, msg = self._recv_response()
                if status in ("INFO", "TEXT"):
                    info_msg = msg
                    continue
                break
        finally:
            self._sock.settimeout(old_timeout)
        if status != "OKAY":
            raise FastbootError(f"flash:{partition} 失败: {status}{msg}")
        return msg or info_msg

    def flash_file(self, partition: str, filepath: str, progress_cb=None) -> str:
        """Read a file and flash it (streamed download + flash)."""
        with open(filepath, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            return self.flash_stream(partition, f, size, progress_cb=progress_cb)

    def flash_data(self, partition: str, data: bytes, progress_cb=None) -> str:
        """Flash in-memory data (download + flash)."""
        return self.flash_stream(partition, io.BytesIO(data), len(data),
                                 progress_cb=progress_cb)

    def flash_stream(self, partition: str, stream, size: int, progress_cb=None) -> str:
        """Flash data streamed from a file-like object (constant memory)."""
        self.download_stream(stream, size, progress_cb=progress_cb)
        return self.flash(partition)

    def reboot(self) -> None:
        """Reboot the device; a dropped connection afterwards is normal."""
        self._send_cmd("reboot")
        try:
            self._recv_response()
        except Exception:
            pass

    def get_all_vars(self) -> dict:
        """Enumerate device variables via getvar:all (INFO stream + final OKAY)."""
        self._send_cmd("getvar:all")
        result = {}
        while True:
            status, msg = self._recv_response()
            if status == "INFO":
                if ":" in msg:
                    k, _, v = msg.partition(":")
                    result[k.strip()] = v.strip()
            elif status == "OKAY":
                # final OKAY may also carry data
                if msg and ":" in msg:
                    k, _, v = msg.partition(":")
                    result[k.strip()] = v.strip()
                break
            else:
                break
        return result

    # ------------------------------------------------------------------
    # Framing internals
    # ------------------------------------------------------------------

    def _send_raw(self, data: bytes):
        self._sock.sendall(data)

    def _send_cmd(self, cmd: str):
        payload = cmd.encode()
        if len(payload) > self.MAX_FRAME:
            raise FastbootError(f"命令过长: {len(payload)} 字节")
        self._send_frame(payload)

    def _send_frame(self, payload: bytes):
        self._send_raw(struct.pack(">Q", len(payload)) + payload)

    def _recv_response(self) -> tuple[str, str]:
        """Read one framed response: 4-byte status + message."""
        frame = self._recv_frame()
        if len(frame) < 4:
            raise FastbootError(f"响应帧过短: {frame!r}")
        status = frame[:4].decode("ascii", errors="replace")
        msg = frame[4:].decode("utf-8", errors="replace")
        return status, msg

    def _recv_frame(self) -> bytes:
        (length,) = struct.unpack(">Q", self._recv_exactly(8))
        if length > self.MAX_FRAME:
            raise FastbootError(f"帧长度非法: {length}")
        return self._recv_exactly(length) if length else b""

    def _recv_exactly(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise FastbootError("连接断开（读取响应时）")
            buf.extend(chunk)
        return bytes(buf)


# ------------------------------------------------------------------
# Convenience: probe a TCP endpoint for a fastboot service
# ------------------------------------------------------------------

def probe_tcp(host: str, port: int, timeout: float = 2.0) -> bool:
    """Quick probe; returns True if a fastboot service answers, never raises."""
    try:
        with FastbootTCPClient(host, port, timeout=int(timeout)) as fb:
            _ = fb.getvar("product")
        return True
    except Exception:
        return False
