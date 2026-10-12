#!/usr/bin/env python3
"""T1 discovery tests: TCP identity, cache round-trip, dedupe."""
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import discovery
from mock_fastboot import MockFastbootDevice


def _start_mock(**kwargs):
    dev = MockFastbootDevice(host="127.0.0.1", port=0, **kwargs)
    t = threading.Thread(target=dev.start, daemon=True)
    t.start()
    for _ in range(100):
        if dev.listening:
            break
        time.sleep(0.02)
    assert dev.listening
    return dev, t


@pytest.fixture()
def mock_dev():
    dev, t = _start_mock(product="TestBoard", serial="TEST-001",
                         mac="AA:BB:CC:DD:EE:FF")
    yield dev
    dev._running = False
    t.join(timeout=3)


@pytest.fixture()
def cache_file(tmp_path, monkeypatch):
    path = tmp_path / "cache.json"
    monkeypatch.setattr(discovery, "CACHE_FILE", str(path))
    return path


def test_discover_tcp_identity(mock_dev):
    found = discovery.discover_tcp(["127.0.0.1"], ports=[mock_dev.port])
    assert len(found) == 1
    d = found[0]
    assert d["id"] == f"tcp:127.0.0.1:{mock_dev.port}"
    assert d["type"] == "tcp"
    assert d["name"] == "TestBoard"
    assert d["product"] == "TestBoard"
    assert d["serial"] == "TEST-001" and d["serialno"] == "TEST-001"
    assert d["mac"] == "aa:bb:cc:dd:ee:ff"  # normalized lowercase


def test_discover_tcp_no_device():
    assert discovery.discover_tcp(["127.0.0.1"], ports=[1], timeout=0.5) == []


def test_scan_all_cache_offline_roundtrip(mock_dev, cache_file):
    found = discovery.scan_all(ports=[mock_dev.port])
    ids = {d["id"] for d in found}
    assert f"tcp:127.0.0.1:{mock_dev.port}" in ids
    assert cache_file.exists()

    # Device disappears -> cached entry comes back flagged offline.
    mock_dev._running = False
    time.sleep(1.5)  # mock accept loop closes its socket within ~1s
    found2 = discovery.scan_all(ports=[mock_dev.port])
    hit = [d for d in found2 if d["id"] == f"tcp:127.0.0.1:{mock_dev.port}"]
    assert hit and hit[0].get("offline") is True


def test_dedupe_prefers_usb():
    usb = discovery._unify("usb", "usb:S1", "Board", "S1", "aa:bb:cc:dd:ee:ff")
    tcp = discovery._unify("tcp", "tcp:1.2.3.4:5554", "Board", "S1",
                           "aa:bb:cc:dd:ee:ff", host="1.2.3.4", port=5554)
    out = discovery._dedupe([tcp, usb])
    assert len(out) == 1
    assert out[0]["source"] == "usb"


def test_arp_mac_returns_string():
    assert isinstance(discovery.arp_mac("127.0.0.1"), str)
