#!/usr/bin/env python3
"""
设备扫描器
自动发现 USB Fastboot 设备 和 TCP Fastboot 设备
"""
import socket
import concurrent.futures
from typing import Optional

from .fastboot_usb import list_usb_devices, FastbootUSBError
from .fastboot_tcp import FastbootTCPClient, FastbootError


# 默认 TCP 扫描端口列表
DEFAULT_TCP_PORTS = [5554, 5555, 5556]

# 常见 TCP Fastboot 主机（本机回环 + 局域网段可由调用方传入）
DEFAULT_TCP_HOSTS = ["127.0.0.1"]


def _probe_tcp_device(host: str, port: int, timeout: float = 1.5) -> Optional[dict]:
    """
    探测单个 host:port 是否运行 Fastboot TCP 服务。
    成功返回设备信息 dict，失败返回 None。
    """
    try:
        with FastbootTCPClient(host, port, timeout=int(timeout)) as fb:
            product = fb.getvar("product")
            serialno = fb.getvar("serialno")
        return {
            "id": f"tcp:{host}:{port}",
            "type": "tcp",
            "host": host,
            "port": port,
            "product": product or "Unknown",
            "serialno": serialno or "",
        }
    except Exception:
        return None


def scan_tcp_devices(
    hosts: Optional[list[str]] = None,
    ports: Optional[list[int]] = None,
    timeout: float = 1.5,
    max_workers: int = 16,
) -> list[dict]:
    """
    并发扫描 TCP Fastboot 设备。
    返回设备列表，每项包含 id/type/host/port/product/serialno。
    """
    hosts = hosts or DEFAULT_TCP_HOSTS
    ports = ports or DEFAULT_TCP_PORTS

    tasks = [(h, p) for h in hosts for p in ports]
    results = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(_probe_tcp_device, h, p, timeout): (h, p)
            for h, p in tasks
        }
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            if result:
                results.append(result)

    # 按端口排序，结果稳定
    results.sort(key=lambda d: (d["host"], d["port"]))
    return results


def scan_usb_devices() -> list[dict]:
    """
    扫描 USB Fastboot 设备。
    返回设备列表，每项包含 id/type/product/serialno。
    """
    raw = list_usb_devices()
    devices = []
    for d in raw:
        # 尝试获取设备信息
        try:
            from .fastboot_usb import FastbootUSBClient
            client = FastbootUSBClient(d["id"], timeout=5)
            product = client.getvar("product")
            serialno = client.getvar("serialno")
        except Exception:
            product = "Unknown"
            serialno = ""
        devices.append({
            "id": d["id"],
            "type": "usb",
            "product": product,
            "serialno": serialno,
        })
    return devices


def scan_all_devices(
    tcp_hosts: Optional[list[str]] = None,
    tcp_ports: Optional[list[int]] = None,
    scan_usb: bool = True,
    scan_tcp: bool = True,
) -> list[dict]:
    """
    同时扫描 USB 和 TCP 设备，返回合并列表。
    USB 设备排在前面。
    """
    devices = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        futures = []
        if scan_usb:
            futures.append(executor.submit(scan_usb_devices))
        if scan_tcp:
            futures.append(executor.submit(
                scan_tcp_devices,
                tcp_hosts,
                tcp_ports,
            ))
        for f in concurrent.futures.as_completed(futures):
            try:
                devices.extend(f.result())
            except Exception:
                pass

    # USB 优先
    devices.sort(key=lambda d: (0 if d["type"] == "usb" else 1, d["id"]))
    return devices
