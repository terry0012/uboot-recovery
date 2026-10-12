#!/usr/bin/env python3
"""
Full-chain API integration tests: create pkg -> flash -> poll progress.

Runs against MockFastbootDevice with failure injection (FAIL / disconnect /
slow flash) to cover abort, cancel and per-device concurrency paths.
"""
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app as app_mod
from mock_fastboot import MockFastbootDevice


def _start_mock(**kwargs):
    kwargs.setdefault("product", "TestBoard")  # matches create-test-pkg device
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
def mock_ok():
    dev, t = _start_mock(product="TestBoard", serial="TEST-001")
    yield dev
    dev._running = False
    t.join(timeout=3)


@pytest.fixture()
def client():
    app_mod.app.config["AUTH_TOKEN"] = ""
    return app_mod.app.test_client()


def _make_pkg(client):
    resp = client.post("/api/create-test-pkg", json={"device": "TestBoard"})
    assert resp.status_code == 200 and resp.get_json()["success"]
    return resp.get_json()["path"]


def _start_flash(client, device_id, pkg_path):
    resp = client.post("/api/flash",
                       json={"device_id": device_id, "pkg_path": pkg_path})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()["task_id"]


def _poll(client, task_id, deadline=30.0):
    end = time.time() + deadline
    while time.time() < end:
        resp = client.get(f"/api/flash/progress/{task_id}")
        body = resp.get_json()
        if body["status"] in ("done", "error", "cancelled"):
            return body
        time.sleep(0.05)
    raise AssertionError("task did not finish in time")


# ------------------------------------------------------------------
# Happy path: full chain over the wire
# ------------------------------------------------------------------

def test_full_flash_flow(client, mock_ok):
    pkg = _make_pkg(client)
    tid = _start_flash(client, f"tcp:127.0.0.1:{mock_ok.port}", pkg)
    body = _poll(client, tid)
    assert body["status"] == "done", body
    assert body["error"] == ""
    assert len(body["steps"]) == 3
    assert all(s["status"] == "done" for s in body["steps"])
    assert mock_ok.partitions["uboot"] == 512 * 1024
    assert mock_ok.partitions["system"] == 1024 * 1024


# ------------------------------------------------------------------
# Failure injection
# ------------------------------------------------------------------

def test_required_partition_fail_aborts(client):
    dev, t = _start_mock(fail_partitions={"boot"})  # boot is required
    try:
        pkg = _make_pkg(client)
        tid = _start_flash(client, f"tcp:127.0.0.1:{dev.port}", pkg)
        body = _poll(client, tid)
        assert body["status"] == "error"
        by_step = {s["partition"]: s["status"] for s in body["steps"]}
        assert by_step["uboot"] == "done"
        assert by_step["boot"] == "error"
        assert by_step["system"] == "waiting"  # aborted, not attempted
    finally:
        dev._running = False
        t.join(timeout=3)


def test_disconnect_aborts(client):
    dev, t = _start_mock(drop_partitions={"boot"})
    try:
        pkg = _make_pkg(client)
        tid = _start_flash(client, f"tcp:127.0.0.1:{dev.port}", pkg)
        body = _poll(client, tid)
        assert body["status"] == "error"
    finally:
        dev._running = False
        t.join(timeout=3)


# ------------------------------------------------------------------
# Cancel and per-device concurrency
# ------------------------------------------------------------------

def test_cancel_task(client):
    # Slow steps make the cancel land at a step boundary deterministically.
    dev, t = _start_mock(flash_delay=2.0)
    try:
        pkg = _make_pkg(client)
        tid = _start_flash(client, f"tcp:127.0.0.1:{dev.port}", pkg)
        time.sleep(0.3)  # let step 1 start
        resp = client.post(f"/api/flash/cancel/{tid}")
        assert resp.status_code == 200
        body = _poll(client, tid, deadline=15.0)
        assert body["status"] == "cancelled"
        by_step = {s["partition"]: s["status"] for s in body["steps"]}
        assert by_step["uboot"] == "done"      # finished before the cancel
        assert by_step["boot"] == "waiting"    # never started
    finally:
        dev._running = False
        t.join(timeout=3)


def test_concurrent_flash_same_device_409(client):
    dev, t = _start_mock(flash_delay=2.0)
    try:
        pkg = _make_pkg(client)
        tid = _start_flash(client, f"tcp:127.0.0.1:{dev.port}", pkg)
        resp = client.post("/api/flash",
                           json={"device_id": f"tcp:127.0.0.1:{dev.port}",
                                 "pkg_path": pkg})
        assert resp.status_code == 409
        # clean up the slow task
        client.post(f"/api/flash/cancel/{tid}")
        _poll(client, tid, deadline=15.0)
    finally:
        dev._running = False
        t.join(timeout=3)


def test_cancel_api_errors(client):
    assert client.post("/api/flash/cancel/nope").status_code == 404
