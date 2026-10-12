#!/usr/bin/env python3
"""Stage-7 guards: model mismatch, partition-size check, retry, report."""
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
def client():
    app_mod.app.config["AUTH_TOKEN"] = ""
    return app_mod.app.test_client()


def _make_pkg(client, device="TestBoard"):
    resp = client.post("/api/create-test-pkg", json={"device": device})
    assert resp.status_code == 200 and resp.get_json()["success"]
    return resp.get_json()["path"]


def _start_flash(client, device_id, pkg_path, **extra):
    resp = client.post("/api/flash",
                       json={"device_id": device_id, "pkg_path": pkg_path, **extra})
    return resp


def _poll(client, task_id, deadline=30.0):
    end = time.time() + deadline
    while time.time() < end:
        body = client.get(f"/api/flash/progress/{task_id}").get_json()
        if body["status"] in ("done", "error", "cancelled"):
            return body
        time.sleep(0.05)
    raise AssertionError("task did not finish in time")


# ------------------------------------------------------------------
# Model mismatch guard
# ------------------------------------------------------------------

def test_model_mismatch_rejected_then_forced(client):
    dev, t = _start_mock(product="TestBoard")
    try:
        pkg = _make_pkg(client, device="OtherBoard")  # manifest.device mismatch
        resp = _start_flash(client, f"tcp:127.0.0.1:{dev.port}", pkg)
        assert resp.status_code == 409
        body = resp.get_json()
        assert body["mismatch"] == {"expected": "OtherBoard", "actual": "TestBoard"}

        resp = _start_flash(client, f"tcp:127.0.0.1:{dev.port}", pkg, force=True)
        assert resp.status_code == 200
        assert _poll(client, resp.get_json()["task_id"])["status"] == "done"
    finally:
        dev._running = False
        t.join(timeout=3)


# ------------------------------------------------------------------
# Partition-size guard
# ------------------------------------------------------------------

def test_partition_size_guard_aborts(client):
    # boot.img in the test pkg is 512 KiB; give boot only 100 bytes.
    dev, t = _start_mock(partition_sizes={"boot": 100})
    try:
        pkg = _make_pkg(client)
        resp = _start_flash(client, f"tcp:127.0.0.1:{dev.port}", pkg)
        assert resp.status_code == 200
        body = _poll(client, resp.get_json()["task_id"])
        assert body["status"] == "error"
        assert "超过分区" in body["error"]
        by_step = {s["partition"]: s["status"] for s in body["steps"]}
        assert by_step["uboot"] == "done" and by_step["boot"] == "error"
    finally:
        dev._running = False
        t.join(timeout=3)


# ------------------------------------------------------------------
# Retry from the first unfinished step
# ------------------------------------------------------------------

def test_retry_skips_done_steps(client):
    dev, t = _start_mock(fail_partitions={"boot"})
    try:
        pkg = _make_pkg(client)
        resp = _start_flash(client, f"tcp:127.0.0.1:{dev.port}", pkg)
        tid = resp.get_json()["task_id"]
        body = _poll(client, tid)
        assert body["status"] == "error"

        dev.fail_partitions.clear()  # fault gone
        resp = client.post(f"/api/flash/retry/{tid}")
        assert resp.status_code == 200
        new_id = resp.get_json()["task_id"]
        assert resp.get_json()["start_step"] == 1  # uboot already done
        body2 = _poll(client, new_id)
        assert body2["status"] == "done"
        assert all(s["status"] == "done" for s in body2["steps"])
        # uboot was NOT re-flashed by the retry
        assert dev.partitions.get("boot") == 512 * 1024
    finally:
        dev._running = False
        t.join(timeout=3)


def test_retry_errors(client):
    assert client.post("/api/flash/retry/nope").status_code == 404


# ------------------------------------------------------------------
# Report download
# ------------------------------------------------------------------

def test_report_download(client):
    dev, t = _start_mock()
    try:
        pkg = _make_pkg(client)
        resp = _start_flash(client, f"tcp:127.0.0.1:{dev.port}", pkg)
        tid = resp.get_json()["task_id"]
        _poll(client, tid)
        resp = client.get(f"/api/flash/report/{tid}")
        assert resp.status_code == 200
        assert "attachment" in resp.headers.get("Content-Disposition", "")
        report = resp.get_json()
        assert report["status"] == "done"
        assert len(report["steps"]) == 3
        assert any("全部烧录完成" in line for line in report["log"])
    finally:
        dev._running = False
        t.join(timeout=3)
