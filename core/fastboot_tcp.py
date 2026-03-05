#!/usr/bin/env python3
"""
Fastboot TCP 协议客户端
实现完整的 Fastboot 协议：握手、getvar、download、flash、reboot
"""
import socket
import time


class FastbootError(Exception):
    pass


class FastbootTCPClient:
    CHUNK_SIZE = 65536  # 64KB per chunk

    def __init__(self, host: str, port: int, timeout: int = 30):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    def connect(self):
        """建立 TCP 连接并完成 Fastboot 握手"""
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.settimeout(self.timeout)
        try:
            self._sock.connect((self.host, self.port))
        except OSError as e:
            self._sock = None
            raise FastbootError(f"连接失败 {self.host}:{self.port} — {e}") from e

        # 握手：发送 FB01，期望 OKAY
        self._send_raw(b"FB01\n")
        status, msg = self._recv_response()
        if status != "OKAY":
            self.disconnect()
            raise FastbootError(f"握手失败: {status}{msg}")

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
    # 公开 API
    # ------------------------------------------------------------------

    def getvar(self, var: str) -> str:
        """获取设备变量，返回值字符串"""
        self._send_cmd(f"getvar:{var}")
        status, msg = self._recv_response()
        if status != "OKAY":
            raise FastbootError(f"getvar:{var} 失败: {status}{msg}")
        return msg

    def download(self, data: bytes, progress_cb=None) -> None:
        """
        下载数据到设备缓冲区
        progress_cb(sent_bytes, total_bytes) 可选进度回调
        """
        size = len(data)
        self._send_cmd(f"download:{size:08x}")
        status, _ = self._recv_response()
        if status != "DATA":
            raise FastbootError(f"download 准备失败: {status}")

        sent = 0
        while sent < size:
            chunk = data[sent: sent + self.CHUNK_SIZE]
            self._sock.sendall(chunk)
            sent += len(chunk)
            if progress_cb:
                progress_cb(sent, size)

        status, msg = self._recv_response()
        if status != "OKAY":
            raise FastbootError(f"download 数据传输失败: {status}{msg}")

    def flash(self, partition: str) -> str:
        """烧录已下载的数据到指定分区，返回设备消息"""
        self._send_cmd(f"flash:{partition}")
        # flash 可能耗时较长，临时延长超时
        old_timeout = self._sock.gettimeout()
        self._sock.settimeout(300)
        try:
            status, msg = self._recv_response()
        finally:
            self._sock.settimeout(old_timeout)
        if status != "OKAY":
            raise FastbootError(f"flash:{partition} 失败: {status}{msg}")
        return msg

    def flash_file(self, partition: str, filepath: str, progress_cb=None) -> str:
        """读取文件并烧录到指定分区（download + flash 组合）"""
        with open(filepath, "rb") as f:
            data = f.read()
        self.download(data, progress_cb=progress_cb)
        return self.flash(partition)

    def flash_data(self, partition: str, data: bytes, progress_cb=None) -> str:
        """烧录内存中的数据到指定分区"""
        self.download(data, progress_cb=progress_cb)
        return self.flash(partition)

    def reboot(self) -> None:
        """重启设备"""
        self._send_cmd("reboot")
        try:
            status, _ = self._recv_response()
        except Exception:
            pass  # 设备重启后连接断开是正常的

    def get_all_vars(self) -> dict:
        """获取所有设备变量（循环读取 INFO 直到 OKAY）"""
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
    # 内部工具
    # ------------------------------------------------------------------

    def _send_raw(self, data: bytes):
        self._sock.sendall(data)

    def _send_cmd(self, cmd: str):
        self._sock.sendall(f"{cmd}\n".encode())

    def _recv_response(self) -> tuple[str, str]:
        """
        读取一条 Fastboot 响应。
        格式：4字节状态码 + 可变长度消息（以 \\n 结尾或超时结束）
        """
        # 先读 4 字节状态
        status_bytes = self._recv_exactly(4)
        status = status_bytes.decode("utf-8", errors="replace")

        # 读剩余消息直到 \n 或超时
        msg_buf = bytearray()
        old_timeout = self._sock.gettimeout()
        self._sock.settimeout(0.5)
        try:
            while True:
                byte = self._sock.recv(1)
                if not byte or byte == b"\n":
                    break
                msg_buf.extend(byte)
        except socket.timeout:
            pass
        finally:
            self._sock.settimeout(old_timeout)

        return status, msg_buf.decode("utf-8", errors="replace").strip()

    def _recv_exactly(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise FastbootError("连接断开（读取响应时）")
            buf.extend(chunk)
        return bytes(buf)


# ------------------------------------------------------------------
# 便捷函数：探测 TCP 端口是否有 Fastboot 服务
# ------------------------------------------------------------------

def probe_tcp(host: str, port: int, timeout: float = 2.0) -> bool:
    """快速探测 host:port 是否有 Fastboot 服务，不抛异常"""
    try:
        with FastbootTCPClient(host, port, timeout=int(timeout)) as fb:
            _ = fb.getvar("product")
        return True
    except Exception:
        return False
