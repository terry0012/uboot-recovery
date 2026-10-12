#!/usr/bin/env python3
"""
Host-side fastboot device discovery (T1 baseline, zero device-side changes).

Design: docs/DISCOVERY.md. The device waits passively; the host probes:
  - USB: enumerate fastboot interfaces, identity via getvar
  - TCP: probe ports, identify via FB01 handshake + getvar, MAC from the
    kernel ARP cache (a completed TCP connect fills the neighbor table)

Unified device dict:
  id       "usb:<serial>" or "tcp:<host>:<port>"
  type     "usb" | "tcp"          (kept for the existing frontend)
  source   same as type
  name     node name (getvar:product)
  product  same as name           (kept for the existing frontend)
  serial   serial number          (serialno alias kept too)
  mac      "aa:bb:cc:dd:ee:ff" or ""
  host/port  tcp devices only
"""
import concurrent.futures
import json
import os
import re
import subprocess

from .fastboot_tcp import FastbootTCPClient
from .fastboot_usb import FastbootUSBClient, list_usb_devices

DEFAULT_TCP_PORTS = [5554, 5555, 5556]
CACHE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          ".device_cache.json")

# getvar names to try for the MAC, uppercase first (spec: OEM vars must not
# start lowercase). Lowercase fallbacks cover common non-compliant vendors.
_MAC_VARS = ("MAC", "Mac", "ethaddr", "macaddr", "Ethaddr")


def _unify(source: str, dev_id: str, product: str, serial: str, mac: str,
           host: str = "", port: int = 0) -> dict:
    return {
        "id": dev_id,
        "type": source,
        "source": source,
        "name": product or "Unknown",
        "product": product or "Unknown",
        "serial": serial or "",
        "serialno": serial or "",
        "mac": (mac or "").lower(),
        "host": host,
        "port": port,
    }


# ------------------------------------------------------------------
# ARP cache: IP -> MAC (no raw sockets needed; TCP connects fill it)
# ------------------------------------------------------------------

def arp_mac(ip: str) -> str:
    """Best-effort MAC lookup from the OS neighbor/ARP table."""
    try:
        out = subprocess.run(["ip", "neigh", "show", ip],
                             capture_output=True, text=True, timeout=2).stdout
        m = re.search(r"([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    try:
        out = subprocess.run(["arp", "-a", ip],
                             capture_output=True, text=True, timeout=2).stdout
        m = re.search(r"([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


# ------------------------------------------------------------------
# Discovery paths
# ------------------------------------------------------------------

def _usb_identity(dev_id: str) -> tuple:
    """(product, serial, mac) via getvar; tolerant of missing variables."""
    product = serial = mac = ""
    try:
        client = FastbootUSBClient(dev_id, timeout=5)
        try:
            product = client.getvar("product")
        except Exception:
            pass
        try:
            serial = client.getvar("serialno")
        except Exception:
            pass
        for var in _MAC_VARS:
            try:
                v = client.getvar(var)
            except Exception:
                continue
            if v and re.match(r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$", v.strip()):
                mac = v.strip()
                break
    except Exception:
        pass
    return product, serial, mac


def discover_usb() -> list:
    devices = []
    for d in list_usb_devices():
        product, serial, mac = _usb_identity(d["id"])
        devices.append(_unify("usb", d["id"], product, serial, mac))
    return devices


def _probe_tcp(host: str, port: int, timeout: float):
    try:
        with FastbootTCPClient(host, port, timeout=int(timeout) or 1) as fb:
            product = fb.getvar("product")
            try:
                serial = fb.getvar("serialno")
            except Exception:
                serial = ""
            mac = ""
            for var in _MAC_VARS:
                try:
                    v = fb.getvar(var)
                except Exception:
                    continue
                if v and re.match(r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$", v.strip()):
                    mac = v.strip()
                    break
        if not mac:
            mac = arp_mac(host)  # TCP connect already populated the cache
        return _unify("tcp", f"tcp:{host}:{port}", product, serial, mac,
                      host=host, port=port)
    except Exception:
        return None


def discover_tcp(hosts, ports=None, timeout: float = 1.5, max_workers: int = 16) -> list:
    """Concurrent TCP probe; a device is anything that survives FB01 + getvar."""
    ports = ports or DEFAULT_TCP_PORTS
    tasks = [(h, p) for h in hosts for p in ports]
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_probe_tcp, h, p, timeout): (h, p) for h, p in tasks}
        for f in concurrent.futures.as_completed(futures):
            dev = f.result()
            if dev:
                results.append(dev)
    results.sort(key=lambda d: (d["host"], d["port"]))
    return results


# ------------------------------------------------------------------
# Merge, dedupe, cache
# ------------------------------------------------------------------

def _dedupe(devices: list) -> list:
    """Same physical device over USB + TCP: prefer USB (more reliable)."""
    devices.sort(key=lambda d: 0 if d["source"] == "usb" else 1)
    seen, out = set(), []
    for d in devices:
        key = d["serial"] or d["mac"] or d["id"]
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def load_cache() -> list:
    try:
        with open(CACHE_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_cache(devices: list):
    try:
        with open(CACHE_FILE, "w") as f:
            json.dump(devices, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def scan_all(extra_hosts=None, ports=None) -> list:
    """USB + TCP discovery, merged/deduped; cache updated for the next scan."""
    extra_hosts = [h.strip() for h in (extra_hosts or []) if h.strip()]
    tcp_hosts = ["127.0.0.1"] + [h for h in extra_hosts if h != "127.0.0.1"]

    devices = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        f_usb = ex.submit(discover_usb)
        f_tcp = ex.submit(discover_tcp, tcp_hosts, ports)
        for f in (f_usb, f_tcp):
            try:
                devices.extend(f.result())
            except Exception:
                pass

    # Cached devices that are currently offline stay discoverable for manual
    # reconnect (static-IP recovery boards keep the same address).
    known = {d["id"] for d in devices}
    for d in load_cache():
        if d.get("id") not in known:
            d["offline"] = True
            devices.append(d)

    devices = _dedupe(devices)
    save_cache([{k: v for k, v in d.items() if k != "offline"} for d in devices])
    return devices
