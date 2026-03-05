#!/usr/bin/env python3
"""
U-Boot Recovery Tool — Flask 后端 v2
"""
import os
import sys
import json
import threading
import webbrowser
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

sys.path.insert(0, os.path.dirname(__file__))

from core.device_scanner import scan_all_devices
from core.fastboot_tcp import FastbootTCPClient, FastbootError
from core.fastboot_usb import FastbootUSBClient, FastbootUSBError
from core.recovery_pkg import load_package, RecoveryPkgError

app = Flask(__name__, static_folder="static", static_url_path="/static")
CORS(app)

UPLOAD_FOLDER = "recovery_packages"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# 烧录任务状态
flash_tasks: dict = {}
flash_lock = threading.Lock()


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
    """扫描 USB + TCP Fastboot 设备"""
    extra_hosts = request.args.get("hosts", "").split(",")
    extra_hosts = [h.strip() for h in extra_hosts if h.strip()]
    tcp_hosts = ["127.0.0.1"] + extra_hosts
    devices = scan_all_devices(tcp_hosts=tcp_hosts)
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
    save_path = os.path.join(UPLOAD_FOLDER, f.filename)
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
             "required": s.required, "size": s.size}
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
        pkg_path = os.path.join(UPLOAD_FOLDER, filename) if filename else ""

    if not device_id or not pkg_path:
        return jsonify({"success": False, "error": "缺少参数"}), 400

    if not os.path.exists(pkg_path):
        return jsonify({"success": False, "error": "恢复包文件不存在"}), 404

    device_type = "tcp" if device_id.startswith("tcp:") else "usb"

    try:
        pkg = load_package(pkg_path)
    except RecoveryPkgError as e:
        return jsonify({"success": False, "error": str(e)}), 400

    import uuid
    task_id = uuid.uuid4().hex
    task = {
        "id": task_id,
        "status": "running",
        "current_step": 0,
        "total_steps": len(pkg.steps),
        "current_partition": "",
        "bytes_sent": 0,
        "bytes_total": 0,
        "step_results": [],
        "steps": [{"partition": s.partition, "status": "waiting", "pct": 0} for s in pkg.steps],
        "error": "",
        "log": [],
    }
    with flash_lock:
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
    # Build per-step progress for frontend
    steps = []
    for r in task.get("step_results", []):
        steps.append({"partition": r["partition"],
                      "status": "done" if r["success"] else "error", "pct": 100})
    cur = task.get("current_partition", "")
    if cur and not any(s["partition"] == cur for s in steps):
        total = task.get("bytes_total", 0)
        sent = task.get("bytes_sent", 0)
        pct = int(sent * 100 / total) if total else 0
        steps.append({"partition": cur, "status": "flashing", "pct": pct})
    return jsonify({
        "status": task["status"],
        "steps": steps,
        "log": "\n".join(task.get("log", [])),
        "error": task.get("error", ""),
    })


def _run_flash_task(task_id, device_id, device_type, pkg):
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
    try:
        if device_type == "tcp":
            host, port = _parse_tcp_id(device_id)
            _flash_via_tcp(task_id, host, port, pkg, log, update, set_step)
        else:
            _flash_via_usb(task_id, device_id, pkg, log, update, set_step)
        update(status="done")
        log("✓ 全部烧录完成")
    except Exception as e:
        update(status="error", error=str(e))
        log(f"✗ 烧录失败: {e}")


def _flash_via_tcp(task_id, host, port, pkg, log, update, set_step):
    with FastbootTCPClient(host, port, timeout=30) as fb:
        for i, step in enumerate(pkg.steps):
            update(current_step=i, current_partition=step.partition,
                   bytes_sent=0, bytes_total=step.size)
            set_step(step.partition, "flashing", 0)
            log(f"[{i+1}/{len(pkg.steps)}] 烧录分区 {step.partition} ({step.size} 字节)")
            data = pkg.read_step_data(step)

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
                msg = fb.flash_data(step.partition, data, progress_cb=progress_cb)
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


def _flash_via_usb(task_id, device_id, pkg, log, update, set_step):
    import tempfile
    client = FastbootUSBClient(device_id, timeout=30)
    for i, step in enumerate(pkg.steps):
        update(current_step=i, current_partition=step.partition,
               bytes_sent=0, bytes_total=step.size)
        set_step(step.partition, "flashing", 0)
        log(f"[{i+1}/{len(pkg.steps)}] 烧录分区 {step.partition} ({step.size} 字节)")
        data = pkg.read_step_data(step)
        suffix = os.path.splitext(step.file)[1] or ".img"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(data)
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
             "required": s.required, "size": s.size}
            for s in pkg.steps
        ],
    })


# ──────────────────────────────────────────────
# 内部工具
# ──────────────────────────────────────────────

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
    port = int(os.environ.get("PORT", 8080))
    print("\n" + "=" * 50)
    print("  U-Boot Recovery Tool v2")
    print(f"  访问地址: http://localhost:{port}")
    print("  支持协议: Fastboot USB + TCP")
    print("=" * 50 + "\n")
    threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
