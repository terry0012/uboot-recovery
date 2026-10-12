#!/usr/bin/env python3
"""打包脚本 - 使用 PyInstaller 生成单文件可执行程序"""
import os
import sys
import subprocess

def build_exe():
    """使用 PyInstaller 打包"""
    sep = ";" if sys.platform == "win32" else ":"
    cmd = [
        "pyinstaller",
        "--onefile",
        "--name=UBootRecovery",
        f"--add-data=index.html{sep}.",
        f"--add-data=static{sep}static",
        f"--add-data=core{sep}core",
        "--hidden-import=flask",
        "--hidden-import=flask_cors",
        "app.py",
    ]
    if os.path.isdir("bins"):
        cmd.append(f"--add-data=bins{sep}bins")
    else:
        print("提示: 未找到 bins/，USB 烧录将依赖系统 fastboot（可运行 download_fastboot.py 获取）")
    print("开始打包...")
    subprocess.run(cmd)
    print("\n✓ 打包完成！输出: dist/UBootRecovery")

if __name__ == '__main__':
    build_exe()
