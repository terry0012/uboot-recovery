# 打包说明（BUILD.md）

使用 PyInstaller 将工具打包为独立可执行文件，目标机器无需安装 Python。

## 环境要求

- Python 3.8+
- 安装依赖（打包需 dev 依赖，含 PyInstaller）：

```bash
pip install -r requirements-dev.txt
```

## 打包步骤

```bash
python build.py
```

等价于手动执行：

```bash
pyinstaller --onefile --name=UBootRecovery \
  --add-data=index.html:. \
  --add-data=static:static \
  --add-data=core:core \
  --hidden-import=flask \
  --hidden-import=flask_cors \
  app.py
```

产物位于 `dist/`：

| 平台 | 产物 |
|------|------|
| Linux/macOS | `dist/UBootRecovery` |
| Windows | `dist/UBootRecovery.exe` |

## 运行

```bash
./dist/UBootRecovery          # Linux/macOS
dist\UBootRecovery.exe        # Windows
```

- 默认端口 8080，可用 `PORT` 环境变量修改
- 启动后自动打开浏览器访问 http://localhost:8080

## USB 烧录的 fastboot 工具

USB 形态烧录依赖 fastboot 可执行文件，运行时按以下顺序查找：

1. `bins/fastboot_linux` 或 `bins/fastboot`（Linux/macOS）、`bins/fastboot.exe`（Windows）
2. 系统 `PATH` 中的 `fastboot`

如需分发独立版本，先下载 fastboot 二进制到 `bins/` 目录：

```bash
python3 download_fastboot.py    # 从 Google 官方源下载当前平台的 fastboot
```

`build.py` 检测到 `bins/` 存在会自动打包进去（等价于手动追加 `--add-data=bins:bins`，Windows 分隔符 `;`）。

> TCP 形态烧录不依赖 fastboot 二进制，开箱即用。

## 各平台注意事项

### Linux
- 打包与运行建议同一发行版（glibc 兼容性）
- USB 访问需要权限（udev 规则或 sudo，见 README）

### Windows
- 首次运行允许防火墙访问
- 杀毒软件可能误报 PyInstaller 单文件产物，可添加信任

### macOS
- 未签名产物首次打开可能被 Gatekeeper 拦截：
  ```bash
  xattr -d com.apple.quarantine dist/UBootRecovery
  ```

## 故障排除

**打包后找不到 index.html / core**：
- 确认在项目根目录执行 `python build.py`
- `--add-data` 路径分隔符 Linux/macOS 用 `:`，Windows 用 `;`（build.py 已自动处理）

**运行时报缺 flask**：
- `--hidden-import=flask` 已包含，如仍有问题检查打包环境是否装齐 `requirements-dev.txt`
