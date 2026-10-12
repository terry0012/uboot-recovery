#!/usr/bin/env python3
"""Security hardening tests: path traversal, size limits, token, sha256."""
import hashlib
import io
import json
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app as app_mod
from core.recovery_pkg import load_package, create_test_package, RecoveryPkgError


def _build_pkg_zip(manifest_overrides=None, blob=b"\x01\x02" * 100) -> bytes:
    buf = io.BytesIO()
    manifest = {
        "device": "TestBoard",
        "version": "1.0.0",
        "steps": [{"partition": "boot", "file": "boot.img", "required": True}],
    }
    if manifest_overrides:
        manifest["steps"][0].update(manifest_overrides)
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("boot.img", blob)
    return buf.getvalue()


@pytest.fixture()
def client():
    app_mod.app.config["AUTH_TOKEN"] = ""
    app_mod.app.config["MAX_CONTENT_LENGTH"] = 2048 * 1024 * 1024
    return app_mod.app.test_client()


# ------------------------------------------------------------------
# Upload filename sanitization
# ------------------------------------------------------------------

def test_upload_sanitizes_traversal_filename(client):
    data = _build_pkg_zip()
    resp = client.post("/api/upload-pkg", data={"file": (io.BytesIO(data), "../evil.zip")},
                       content_type="multipart/form-data")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["success"] is True
    saved = os.path.basename(body["path"])
    assert ".." not in saved and "/" not in saved
    assert os.path.exists(body["path"])
    # name is namespaced with a uuid prefix to avoid overwrites
    assert "_" in saved


def test_upload_rejects_invalid_pkg(client):
    resp = client.post("/api/upload-pkg", data={"file": (io.BytesIO(b"not a zip"), "x.zip")},
                       content_type="multipart/form-data")
    assert resp.status_code == 400
    assert resp.get_json()["success"] is False


# ------------------------------------------------------------------
# Path containment on /api/flash
# ------------------------------------------------------------------

def test_flash_rejects_absolute_outside_path(client):
    resp = client.post("/api/flash", json={
        "device_id": "tcp:127.0.0.1:1", "pkg_path": "/etc/passwd"})
    assert resp.status_code == 400
    assert "非法" in resp.get_json()["error"]


def test_flash_rejects_traversal_filename(client):
    resp = client.post("/api/flash", json={
        "device_id": "tcp:127.0.0.1:1", "filename": "../../etc/passwd"})
    # basename() strips the traversal; the package then simply doesn't exist
    assert resp.status_code in (400, 404)
    assert resp.get_json()["success"] is False


# ------------------------------------------------------------------
# Access token
# ------------------------------------------------------------------

def test_auth_token_enforced(client):
    app_mod.app.config["AUTH_TOKEN"] = "s3cret"
    try:
        assert client.get("/api/flash/progress/x").status_code == 401
        resp = client.get("/api/flash/progress/x",
                          headers={"X-Auth-Token": "s3cret"})
        assert resp.status_code == 404  # authorized: task not found
        # Page itself stays reachable without a token.
        assert client.get("/").status_code == 200
    finally:
        app_mod.app.config["AUTH_TOKEN"] = ""


# ------------------------------------------------------------------
# Upload size limit
# ------------------------------------------------------------------

def test_upload_too_large(client):
    app_mod.app.config["MAX_CONTENT_LENGTH"] = 512
    try:
        resp = client.post("/api/upload-pkg",
                           data={"file": (io.BytesIO(b"x" * 4096), "big.zip")},
                           content_type="multipart/form-data")
        assert resp.status_code == 413
    finally:
        app_mod.app.config["MAX_CONTENT_LENGTH"] = 2048 * 1024 * 1024


# ------------------------------------------------------------------
# manifest sha256 verification
# ------------------------------------------------------------------

def test_sha256_verify_ok(tmp_path):
    blob = b"\xAB" * 256
    zdata = _build_pkg_zip(
        {"sha256": hashlib.sha256(blob).hexdigest()}, blob=blob)
    p = tmp_path / "good.zip"
    p.write_bytes(zdata)
    pkg = load_package(str(p))
    assert pkg.verify_all() is True


def test_sha256_verify_mismatch(tmp_path):
    zdata = _build_pkg_zip({"sha256": "0" * 64})
    p = tmp_path / "bad.zip"
    p.write_bytes(zdata)
    pkg = load_package(str(p))
    with pytest.raises(RecoveryPkgError, match="sha256"):
        pkg.verify_all()


def test_sha256_bad_format_rejected(tmp_path):
    zdata = _build_pkg_zip({"sha256": "abc"})
    p = tmp_path / "fmt.zip"
    p.write_bytes(zdata)
    with pytest.raises(RecoveryPkgError, match="sha256"):
        load_package(str(p))


def test_test_package_has_valid_hashes(tmp_path):
    out = tmp_path / "t.zip"
    create_test_package(str(out), device="TestBoard")
    pkg = load_package(str(out))
    assert all(s.sha256 for s in pkg.steps)
    assert pkg.verify_all() is True
