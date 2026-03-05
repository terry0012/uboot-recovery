#!/usr/bin/env python3
"""
恢复包解析器
支持 zip 格式恢复包，包含 manifest.json 描述烧录步骤
"""
import json
import os
import zipfile
from dataclasses import dataclass, field
from typing import Optional


class RecoveryPkgError(Exception):
    pass


@dataclass
class FlashStep:
    partition: str          # 目标分区名，如 "boot", "system"
    file: str               # zip 内的文件名
    required: bool = True   # 是否必须成功
    size: int = 0           # 文件大小（字节），解析时填充


@dataclass
class RecoveryPackage:
    device: str                     # 设备型号标识
    version: str                    # 固件版本
    description: str = ""           # 可选描述
    steps: list[FlashStep] = field(default_factory=list)
    # 内部：zip 文件路径
    _zip_path: str = field(default="", repr=False)

    @property
    def zip_path(self) -> str:
        return self._zip_path

    def total_size(self) -> int:
        return sum(s.size for s in self.steps)

    def read_step_data(self, step: FlashStep) -> bytes:
        """从 zip 中读取指定步骤的文件数据"""
        with zipfile.ZipFile(self._zip_path, "r") as zf:
            return zf.read(step.file)


def load_package(zip_path: str) -> RecoveryPackage:
    """
    加载并解析恢复包 zip 文件。
    zip 内必须包含 manifest.json。
    """
    if not os.path.exists(zip_path):
        raise RecoveryPkgError(f"文件不存在: {zip_path}")

    if not zipfile.is_zipfile(zip_path):
        raise RecoveryPkgError("不是有效的 zip 文件")

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()

        # 读取 manifest
        if "manifest.json" not in names:
            raise RecoveryPkgError("恢复包缺少 manifest.json")

        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except json.JSONDecodeError as e:
            raise RecoveryPkgError(f"manifest.json 格式错误: {e}") from e

        # 校验必填字段
        for key in ("device", "version", "steps"):
            if key not in manifest:
                raise RecoveryPkgError(f"manifest.json 缺少字段: {key}")

        steps = []
        for i, raw in enumerate(manifest["steps"]):
            if "partition" not in raw or "file" not in raw:
                raise RecoveryPkgError(f"steps[{i}] 缺少 partition 或 file 字段")

            fname = raw["file"]
            if fname not in names:
                raise RecoveryPkgError(f"steps[{i}]: 文件 '{fname}' 不在 zip 中")

            info = zf.getinfo(fname)
            steps.append(FlashStep(
                partition=raw["partition"],
                file=fname,
                required=raw.get("required", True),
                size=info.file_size,
            ))

        pkg = RecoveryPackage(
            device=manifest["device"],
            version=manifest["version"],
            description=manifest.get("description", ""),
            steps=steps,
            _zip_path=zip_path,
        )

    return pkg


def create_test_package(output_path: str, device: str = "TestBoard") -> str:
    """
    创建一个用于测试的恢复包 zip（包含假数据）。
    返回 zip 文件路径。
    """
    import io

    manifest = {
        "device": device,
        "version": "1.0.0-test",
        "description": "测试恢复包",
        "steps": [
            {"partition": "uboot",  "file": "uboot.bin",  "required": True},
            {"partition": "boot",   "file": "boot.img",   "required": True},
            {"partition": "system", "file": "system.img", "required": False},
        ]
    }

    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        # 假数据：各 512KB
        zf.writestr("uboot.bin",  b"\xAA" * 512 * 1024)
        zf.writestr("boot.img",   b"\xBB" * 512 * 1024)
        zf.writestr("system.img", b"\xCC" * 1024 * 1024)

    return output_path
