#!/usr/bin/env python3
"""
Protocol conformance tests for the AOSP fastboot "TCP Protocol v1" transport.

Test vectors come from the spec Example Session:
  getvar:version -> OKAY0.4
  getvar:none    -> FAILUnknown variable
  download:00001234 -> DATA00001234 -> <raw bytes> -> OKAY
  flash:<partition> -> INFO... -> OKAY
"""
import os
import socket
import struct
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.fastboot_tcp import FastbootTCPClient, FastbootError, probe_tcp
from mock_fastboot import MockFastbootDevice, FLASHED_DIR


@pytest.fixture()
def mock_device():
    """Start a MockFastbootDevice on a random free port."""
    dev = MockFastbootDevice(host="127.0.0.1", port=0,
                             product="TestBoard", serial="TEST-001")
    t = threading.Thread(target=dev.start, daemon=True)
    t.start()
    for _ in range(100):
        if dev.listening:
            break
        time.sleep(0.02)
    assert dev.listening, "mock device failed to start"
    yield dev
    dev._running = False
    t.join(timeout=3)


# ------------------------------------------------------------------
# Framing unit tests (socketpair)
# ------------------------------------------------------------------

def _pair_client():
    a, b = socket.socketpair()
    client = FastbootTCPClient("local", 0)
    client._sock = a
    return client, b


def test_frame_roundtrip():
    client, peer = _pair_client()
    try:
        peer.sendall(struct.pack(">Q", 7) + b"OKAY0.4")
        assert client._recv_response() == ("OKAY", "0.4")

        client._send_cmd("getvar:version")
        raw = peer.recv(64)
        assert raw == struct.pack(">Q", 14) + b"getvar:version"
    finally:
        peer.close()
        client.disconnect()


def test_frame_split_across_packets():
    client, peer = _pair_client()
    try:
        payload = struct.pack(">Q", 6) + b"FAILxx"
        # Feed byte-by-byte to exercise partial reads.
        def feeder():
            for i in range(len(payload)):
                peer.sendall(payload[i:i + 1])
                time.sleep(0.001)
        threading.Thread(target=feeder, daemon=True).start()
        assert client._recv_response() == ("FAIL", "xx")
    finally:
        peer.close()
        client.disconnect()


def test_oversized_frame_rejected():
    client, peer = _pair_client()
    try:
        peer.sendall(struct.pack(">Q", 99999))
        with pytest.raises(FastbootError):
            client._recv_frame()
    finally:
        peer.close()
        client.disconnect()


# ------------------------------------------------------------------
# Handshake
# ------------------------------------------------------------------

def test_handshake_ok(mock_device):
    s = socket.create_connection(("127.0.0.1", mock_device.port), timeout=5)
    try:
        s.sendall(b"FB01")
        assert s.recv(4) == b"FB01"
    finally:
        s.close()


def test_handshake_rejects_malformed(mock_device):
    s = socket.create_connection(("127.0.0.1", mock_device.port), timeout=5)
    try:
        s.sendall(b"XY99")
        s.settimeout(5)
        # Server drops the connection on a malformed handshake (no frames).
        assert s.recv(64) == b""
    finally:
        s.close()


# ------------------------------------------------------------------
# Spec Example Session vectors (integration with mock device)
# ------------------------------------------------------------------

def test_getvar_version(mock_device):
    with FastbootTCPClient("127.0.0.1", mock_device.port, timeout=5) as fb:
        assert fb.getvar("version") == "0.4"
        assert fb.getvar("product") == "TestBoard"
        assert fb.getvar("serialno") == "TEST-001"


def test_getvar_unknown_fails(mock_device):
    with FastbootTCPClient("127.0.0.1", mock_device.port, timeout=5) as fb:
        with pytest.raises(FastbootError, match="FAIL"):
            fb.getvar("none")


def test_download_data_phase(mock_device):
    data = bytes(range(256)) * 8  # 2 KiB
    progress = []
    with FastbootTCPClient("127.0.0.1", mock_device.port, timeout=5) as fb:
        fb.download(data, progress_cb=lambda sent, total: progress.append((sent, total)))
    assert mock_device.partitions == {}  # download only stages
    assert progress and progress[-1] == (len(data), len(data))


def test_flash_with_info_frames(mock_device):
    data = b"\xAB" * 4096
    with FastbootTCPClient("127.0.0.1", mock_device.port, timeout=10) as fb:
        msg = fb.flash_data("boot", data)
    # Mock sends INFO("erasing flash") INFO("writing flash") OKAY.
    assert mock_device.partitions.get("boot") == len(data)
    out = os.path.join(FLASHED_DIR, "boot.img")
    assert os.path.exists(out)
    with open(out, "rb") as f:
        assert f.read() == data
    assert msg  # INFO text surfaces as the flash message


def test_get_all_vars(mock_device):
    with FastbootTCPClient("127.0.0.1", mock_device.port, timeout=5) as fb:
        vars_ = fb.get_all_vars()
    assert vars_["product"] == "TestBoard"
    assert vars_["serialno"] == "TEST-001"
    assert vars_["version"] == "0.4"


def test_probe_tcp(mock_device):
    assert probe_tcp("127.0.0.1", mock_device.port, timeout=2) is True
    assert probe_tcp("127.0.0.1", 1, timeout=1) is False
