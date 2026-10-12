#!/usr/bin/env python3
"""
U-Boot Recovery Tool — Flask 后端 v2
"""
import logging
import os
import shutil
import sys
import threading
import time
import uuid
import webbrowser
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from werkzeug.utils import secure_filename

sys.path.insert(0, os.path.dirname(__file__))

from core.discovery import scan_all as discover_all
from core.fastboot_tcp import FastbootTCPClient, FastbootError
from core.fastboot_usb import FastbootUSBClient, FastbootUSBError
from core.recovery_pkg import load_package, RecoveryPkgError

app = Flask(__name__, static_folder="static", static_url_path="/static")

UPLOAD_FOLDER = "recovery_packages"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_UPLOAD_MB", "2048")) * 1024 * 1024
app.config["AUTH_TOKEN"] = os.environ.get("AUTH_TOKEN", "")

# Same-origin by default; extra origins only when explicitly configured.
_cors_origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
if _cors_origins:
    CORS(app, origins=_cors_origins)


@app.before_request
def _require_token():
    if (app.config["AUTH_TOKEN"] and request.path.startswith("/api/")
            and request.headers.get("X-Auth-Token") != app.config["AUTH_TOKEN"]):
        return jsonify({"success": False, "error": "需要访问令牌"}), 401


@app.errorhandler(413)
def _too_large(_e):
    return jsonify({"success": False, "error": "上传文件超过大小限制"}), 413

# 烧录任务状态
flash_tasks: dict = {}
flash_lock = threading.Lock()
TASK_TTL_SECONDS = 30 * 60
logger = logging.getLogger("uboot-recovery")


class FlashCancelled(Exception):
    pass


def _cleanup_tasks():
    """Drop finished tasks older than TASK_TTL_SECONDS."""
    now = time.time()
    with flash_lock:
        stale = [tid for tid, t in flash_tasks.items()
                 if t["status"] != "running"
                 and now - t.get("finished_at", now) > TASK_TTL_SECONDS]
        for tid in stale:
            del flash_tasks[tid]


# ──────────────────────────────────────────────
# 静态页面
# ──────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory(".", "index.html")


# ──────────────────────────────────────────────
# 设备扫描
# ──────────────────────────────────────────────

@app.route("/api/scan", methods=["GET"])
def scan_devices():
    """扫描 USB + TCP Fastboot 设备（含 MAC/序列号/节点名）"""
    extra_hosts = request.args.get("hosts", "").split(",")
    extra_hosts = [h.strip() for h in extra_hosts if h.strip()]
    devices = discover_all(extra_hosts=extra_hosts)
    return jsonify({"devices": devices, "count": len(devices)})


@app.route("/api/device-info", methods=["POST"])
def device_info():
    """获取单个设备的详细信息"""
    data = request.json or {}
    device_id: str = data.get("device_id", data.get("id", ""))
    if not device_id:
        return jsonify({"success": False, "error": "缺少设备 id"}), 400
    try:
        if device_id.startswith("tcp:"):
            host, port = _parse_tcp_id(device_id)
            with FastbootTCPClient(host, port) as fb:
                vars_ = fb.get_all_vars()
        else:
            client = FastbootUSBClient(device_id)
            vars_ = client.get_all_vars()
        return jsonify({"success": True, "vars": vars_})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


# ──────────────────────────────────────────────
# 恢复包
# ──────────────────────────────────────────────

@app.route("/api/upload-pkg", methods=["POST"])
def upload_pkg():
    """上传恢复包 zip 文件"""
    if "file" not in request.files:
        return jsonify({"success": False, "error": "未找到文件"}), 400
    f = request.files["file"]
    if not f.filename:
        return jsonify({"success": False, "error": "文件名为空"}), 400
    # Sanitize and namespace the stored name to prevent traversal/overwrite.
    name = secure_filename(f.filename) or "pkg.zip"
    save_path = os.path.join(UPLOAD_FOLDER, f"{uuid.uuid4().hex[:8]}_{name}")
    f.save(save_path)
    try:
        pkg = load_package(save_path)
    except RecoveryPkgError as e:
        os.remove(save_path)
        return jsonify({"success": False, "error": str(e)}), 400
    return jsonify({
        "success": True,
        "path": save_path,
        "device": pkg.device,
        "version": pkg.version,
        "description": pkg.description,
        "total_size": pkg.total_size(),
        "steps": [
            {"partition": s.partition, "file": s.file,
             "required": s.required, "size": s.size, "sha256": s.sha256}
            for s in pkg.steps
        ],
    })


# ──────────────────────────────────────────────
# 烧录（异步任务 + 轮询进度）
# ──────────────────────────────────────────────

@app.route("/api/flash", methods=["POST"])
def start_flash():
    """启动烧录任务（异步），返回 task_id"""
    data = request.json or {}
    device_id: str = data.get("device_id", "")
    pkg_path: str = data.get("pkg_path", "")
    if not pkg_path:
        filename = data.get("filename", "")
        pkg_path = os.path.join(UPLOAD_FOLDER, os.path.basename(filename)) if filename else ""

    if not device_id or not pkg_path:
        return jsonify({"success": False, "error": "缺少参数"}), 400

    pkg_path = _safe_pkg_path(pkg_path)
    if pkg_path is None:
        return jsonify({"success": False, "error": "非法的恢复包路径"}), 400

    if not os.path.exists(pkg_path):
        return jsonify({"success": False, "error": "恢复包文件不存在"}), 404

    device_type = "tcp" if device_id.startswith("tcp:") else "usb"

    try:
        pkg = load_package(pkg_path)
        pkg.verify_all()
    except RecoveryPkgError as e:
        return jsonify({"success": False, "error": str(e)}), 400

    # Guard against flashing the wrong board: manifest.device must match the
    # device's product unless the caller explicitly forces (force=true).
    actual = _device_product(device_id, device_type)
    if actual and pkg.device and actual != pkg.device and not data.get("force"):
        return jsonify({
            "success": False,
            "mismatch": {"expected": pkg.device, "actual": actual},
            "error": f"机型不匹配: 恢复包={pkg.device}，设备={actual}；确认无误请 force 重试",
        }), 409

    _cleanup_tasks()
    task_id = uuid.uuid4().hex
    task = _new_task(task_id, device_id, pkg_path, pkg,
                     force=bool(data.get("force")))
    with flash_lock:
        # One flash at a time per device: concurrent writes would interleave
        # downloads on a single fastboot session.
        if any(t["status"] == "running" and t.get("device_id") == device_id
               for t in flash_tasks.values()):
            return jsonify({"success": False, "error": "该设备正在烧录中"}), 409
        flash_tasks[task_id] = task

    threading.Thread(
        target=_run_flash_task,
        args=(task_id, device_id, device_type, pkg),
        daemon=True,
    ).start()

    return jsonify({"task_id": task_id})


@app.route("/api/flash/progress/<task_id>", methods=["GET"])
def flash_progress(task_id: str):
    """轮询烧录进度"""
    with flash_lock:
        task = flash_tasks.get(task_id)
    if not task:
        return jsonify({"error": "任务不存在"}), 404
    # Full step list including still-waiting steps (the UI renders them all).
    steps = [{"partition": s["partition"], "status": s["status"], "pct": s["pct"]}
             for s in task.get("steps", [])]
    return jsonify({
        "status": task["status"],
        "steps": steps,
        "log": "\n".join(task.get("log", [])),
        "error": task.get("error", ""),
    })


@app.route("/api/flash/cancel/<task_id>", methods=["POST"])
def flash_cancel(task_id: str):
    """请求取消烧录任务（在下一个步骤间隙生效）"""
    with flash_lock:
        task = flash_tasks.get(task_id)
        if not task:
            return jsonify({"error": "任务不存在"}), 404
        if task["status"] != "running":
            return jsonify({"error": "任务已结束"}), 400
        task["cancel"] = True
    logger.info("flash task %s cancel requested", task_id)
    return jsonify({"status": "cancelling"})


@app.route("/api/flash/retry/<task_id>", methods=["POST"])
def flash_retry(task_id: str):
    """从第一个未完成步骤重开任务（已完成步骤跳过）"""
    with flash_lock:
        old = flash_tasks.get(task_id)
    if not old:
        return jsonify({"error": "任务不存在"}), 404
    if old["status"] == "running":
        return jsonify({"error": "任务仍在运行"}), 400
    start_step = next((i for i, s in enumerate(old["steps"]) if s["status"] != "done"),
                      len(old["steps"]))
    if start_step >= len(old["steps"]):
        return jsonify({"error": "没有可重试的步骤"}), 400
    try:
        pkg = load_package(old["pkg_path"])
    except RecoveryPkgError as e:
        return jsonify({"success": False, "error": str(e)}), 400

    device_id = old["device_id"]
    device_type = "tcp" if device_id.startswith("tcp:") else "usb"
    _cleanup_tasks()
    new_id = uuid.uuid4().hex
    task = _new_task(new_id, device_id, old["pkg_path"], pkg,
                     start_step=start_step, force=old.get("force", False))
    with flash_lock:
        if any(t["status"] == "running" and t.get("device_id") == device_id
               for t in flash_tasks.values()):
            return jsonify({"success": False, "error": "该设备正在烧录中"}), 409
        flash_tasks[new_id] = task
    threading.Thread(
        target=_run_flash_task,
        args=(new_id, device_id, device_type, pkg, start_step),
        daemon=True,
    ).start()
    logger.info("flash retry: %s -> %s from step %d", task_id, new_id, start_step)
    return jsonify({"task_id": new_id, "start_step": start_step})


@app.route("/api/flash/report/<task_id>", methods=["GET"])
def flash_report(task_id: str):
    """烧录报告下载（JSON）"""
    with flash_lock:
        task = flash_tasks.get(task_id)
        if not task:
            return jsonify({"error": "任务不存在"}), 404
        report = {k: task.get(k) for k in
                  ("id", "device_id", "status", "error",
                   "started_at", "finished_at", "steps", "step_results", "log")}
    resp = jsonify(report)
    resp.headers["Content-Disposition"] = \
        f"attachment; filename=flash_report_{task_id[:8]}.json"
    return resp


def _new_task(task_id: str, device_id: str, pkg_path: str, pkg,
              start_step: int = 0, force: bool = False) -> dict:
    """Create a task record; steps before start_step preset as done (retry)."""
    steps = []
    for i, s in enumerate(pkg.steps):
        done = i < start_step
        steps.append({"partition": s.partition,
                      "status": "done" if done else "waiting",
                      "pct": 100 if done else 0})
    return {
        "id": task_id,
        "device_id": device_id,
        "pkg_path": pkg_path,
        "force": force,
        "status": "running",
        "current_step": start_step,
        "total_steps": len(pkg.steps),
        "current_partition": "",
        "bytes_sent": 0,
        "bytes_total": 0,
        "step_results": [],
        "steps": steps,
        "error": "",
        "log": [],
        "cancel": False,
        "started_at": time.time(),
        "finished_at": 0,
    }


def _run_flash_task(task_id, device_id, device_type, pkg, start_step=0):
    def log(msg):
        with flash_lock:
            flash_tasks[task_id]["log"].append(msg)

    def update(**kwargs):
        with flash_lock:
            flash_tasks[task_id].update(kwargs)

    def set_step(partition, status, pct=None):
        with flash_lock:
            for s in flash_tasks[task_id]["steps"]:
                if s["partition"] == partition:
                    s["status"] = status
                    if pct is not None:
                        s["pct"] = pct
                    break

    log(f"开始烧录设备 {device_id}，共 {len(pkg.steps)} 个分区")
    logger.info("flash task %s started: device=%s steps=%d",
                task_id, device_id, len(pkg.steps))
    try:
        if device_type == "tcp":
            host, port = _parse_tcp_id(device_id)
            _flash_via_tcp(task_id, host, port, pkg, log, update, set_step, start_step)
        else:
            _flash_via_usb(task_id, device_id, pkg, log, update, set_step, start_step)
        update(status="done", finished_at=time.time())
        log("✓ 全部烧录完成")
        logger.info("flash task %s done", task_id)
    except FlashCancelled:
        update(status="cancelled", finished_at=time.time())
        log("✗ 任务已取消")
        logger.info("flash task %s cancelled", task_id)
    except Exception as e:
        update(status="error", error=str(e), finished_at=time.time())
        log(f"✗ 烧录失败: {e}")
        logger.exception("flash task %s failed", task_id)


def _flash_via_tcp(task_id, host, port, pkg, log, update, set_step, start_step=0):
    with FastbootTCPClient(host, port, timeout=30) as fb:
        for i, step in enumerate(pkg.steps):
            if i < start_step:
                continue
            if flash_tasks[task_id].get("cancel"):
                raise FlashCancelled()
            update(current_step=i, current_partition=step.partition,
                   bytes_sent=0, bytes_total=step.size)
            set_step(step.partition, "flashing", 0)
            log(f"[{i+1}/{len(pkg.steps)}] 烧录分区 {step.partition} ({step.size} 字节)")
            # Streamed verify + flash keeps memory flat for huge images.
            # Hash mismatch aborts the whole task: a corrupt package puts
            # every step in question, even optional ones.
            pkg.verify_step(step)

            def progress_cb(sent, total, _part=step.partition, _tid=task_id):
                pct = int(sent * 100 / total) if total else 0
                with flash_lock:
                    flash_tasks[_tid]["bytes_sent"] = sent
                    flash_tasks[_tid]["bytes_total"] = total
                    for s in flash_tasks[_tid]["steps"]:
                        if s["partition"] == _part:
                            s["pct"] = pct
                            break

            try:
                _check_partition_size(fb.getvar, step)
                with pkg.open_step(step) as src:
                    msg = fb.flash_stream(step.partition, src, step.size,
                                          progress_cb=progress_cb)
                set_step(step.partition, "done", 100)
                log(f"  ✓ {step.partition} 完成: {msg}")
                with flash_lock:
                    flash_tasks[task_id]["step_results"].append(
                        {"partition": step.partition, "success": True, "message": msg})
            except FastbootError as e:
                set_step(step.partition, "error")
                log(f"  ✗ {step.partition} 失败: {e}")
                with flash_lock:
                    flash_tasks[task_id]["step_results"].append(
                        {"partition": step.partition, "success": False, "message": str(e)})
                if step.required:
                    raise
        log("发送重启命令...")
        try:
            fb.reboot()
        except Exception:
            pass


def _flash_via_usb(task_id, device_id, pkg, log, update, set_step, start_step=0):
    import tempfile
    client = FastbootUSBClient(device_id, timeout=30)
    for i, step in enumerate(pkg.steps):
        if i < start_step:
            continue
        if flash_tasks[task_id].get("cancel"):
            raise FlashCancelled()
        update(current_step=i, current_partition=step.partition,
               bytes_sent=0, bytes_total=step.size)
        set_step(step.partition, "flashing", 0)
        log(f"[{i+1}/{len(pkg.steps)}] 烧录分区 {step.partition} ({step.size} 字节)")
        pkg.verify_step(step)
        suffix = os.path.splitext(step.file)[1] or ".img"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            with pkg.open_step(step) as src:
                shutil.copyfileobj(src, tmp)  # stream out of the zip
            tmp_path = tmp.name

        def progress_cb(sent, total, _part=step.partition, _tid=task_id):
            pct = int(sent * 100 / total) if total else 0
            with flash_lock:
                flash_tasks[_tid]["bytes_sent"] = sent
                flash_tasks[_tid]["bytes_total"] = total
                for s in flash_tasks[_tid]["steps"]:
                    if s["partition"] == _part:
                        s["pct"] = pct
                        break

        try:
            _check_partition_size(client.getvar, step, error_cls=FastbootUSBError)
            msg = client.flash_file(step.partition, tmp_path, progress_cb=progress_cb)
            set_step(step.partition, "done", 100)
            log(f"  ✓ {step.partition} 完成: {msg}")
            with flash_lock:
                flash_tasks[task_id]["step_results"].append(
                    {"partition": step.partition, "success": True, "message": msg})
        except FastbootUSBError as e:
            set_step(step.partition, "error")
            log(f"  ✗ {step.partition} 失败: {e}")
            with flash_lock:
                flash_tasks[task_id]["step_results"].append(
                    {"partition": step.partition, "success": False, "message": str(e)})
            if step.required:
                raise
        finally:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
    log("发送重启命令...")
    try:
        client.reboot()
    except Exception:
        pass


# ──────────────────────────────────────────────
# 工具接口
# ──────────────────────────────────────────────

@app.route("/api/create-test-pkg", methods=["POST"])
def create_test_pkg():
    """生成测试用恢复包"""
    from core.recovery_pkg import create_test_package
    data = request.json or {}
    device = data.get("device", "TestBoard")
    out_path = os.path.join(UPLOAD_FOLDER, f"test_{device}.zip")
    create_test_package(out_path, device=device)
    pkg = load_package(out_path)
    return jsonify({
        "success": True,
        "path": out_path,
        "device": pkg.device,
        "version": pkg.version,
        "description": pkg.description,
        "total_size": pkg.total_size(),
        "steps": [
            {"partition": s.partition, "file": s.file,
             "required": s.required, "size": s.size, "sha256": s.sha256}
            for s in pkg.steps
        ],
    })


# ──────────────────────────────────────────────
# 内部工具
# ──────────────────────────────────────────────

def _safe_pkg_path(path: str):
    """Resolve a package path; reject anything outside UPLOAD_FOLDER."""
    real = os.path.realpath(path)
    root = os.path.realpath(UPLOAD_FOLDER)
    if real != root and not real.startswith(root + os.sep):
        return None
    return real


def _device_product(device_id: str, device_type: str) -> str:
    """Best-effort getvar:product; empty when the device can't be queried."""
    try:
        if device_type == "tcp":
            host, port = _parse_tcp_id(device_id)
            with FastbootTCPClient(host, port, timeout=5) as fb:
                return fb.getvar("product")
        return FastbootUSBClient(device_id, timeout=5).getvar("product")
    except Exception:
        return ""


def _check_partition_size(getvar, step, error_cls=FastbootError):
    """Fail early when the image is bigger than the target partition."""
    try:
        limit_hex = getvar(f"partition-size:{step.partition}")
    except Exception:
        return  # device doesn't expose partition sizes
    try:
        limit = int(str(limit_hex).strip(), 16)
    except ValueError:
        return
    if step.size > limit:
        raise error_cls(
            f"镜像 {step.size} 字节超过分区 {step.partition} 容量 {limit} 字节")


def _parse_tcp_id(device_id: str) -> tuple:
    """解析 'tcp:host:port' → (host, port)"""
    parts = device_id.removeprefix("tcp:").rsplit(":", 1)
    if len(parts) != 2:
        raise ValueError(f"无效的 TCP 设备 ID: {device_id}")
    return parts[0], int(parts[1])


# ──────────────────────────────────────────────
# 启动
# ──────────────────────────────────────────────

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    port = int(os.environ.get("PORT", 8080))
    host = os.environ.get("HOST", "127.0.0.1")
    print("\n" + "=" * 50)
    print("  U-Boot Recovery Tool v2")
    print(f"  访问地址: http://localhost:{port}")
    print(f"  绑定地址: {host}（局域网访问需 HOST=0.0.0.0）")
    print("  支持协议: Fastboot USB + TCP")
    print("=" * 50 + "\n")
    threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    app.run(host=host, port=port, debug=False, threaded=True)
