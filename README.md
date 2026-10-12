# U-Boot Recovery Tool

基于 Web 的嵌入式设备**变砖恢复**工具：设备进入 Fastboot 模式等待，在浏览器中上传恢复包完成分区烧录。

![License](https://img.shields.io/badge/license-MIT-blue.svg)
![Python](https://img.shields.io/badge/python-3.8+-blue.svg)

## 🎯 恢复场景

设备变砖或需要重刷固件时：

1. 设备开机按**特殊组合键**进入 Fastboot 模式（不同型号组合键不同），挂起等待主机
2. 主机侧连接设备：
   - **形态 A · USB 线**：USB-only 设备，插线即被识别
   - **形态 B · 网线**：无 USB 数据的设备，网线连接 + 设备端静态 IP
3. 本工具发现设备、核对身份（序列号/MAC），上传恢复包并烧录

设备是被动等待者，所有发现与烧录动作都由主机侧主动完成。

## ✨ 特性

- 🔧 **专注 Fastboot**：USB（fastboot 工具封装）+ TCP（自实现协议客户端），不支持 ADB
- 🔍 **自动设备发现**：USB + 网段探测，节点名/序列号/MAC 直接展示；离线设备自动缓存，插线即识别
- 🛑 **安全刷写**：机型拦截、分区容量校验、sha256 校验、烧录前身份对照确认
- 📦 **恢复包模型**：zip 包内 `manifest.json` 描述烧录步骤，按序烧录、单步成败可控
- ⚡ **异步烧录**：任务化执行，实时进度与日志轮询，支持取消、单步续传重试、报告导出
- 🌐 **Web 界面**：浏览器操作，深色主题，三步向导（设备 → 恢复包 → 烧录）
- 🧪 **模拟设备**：内置 mock Fastboot TCP 服务器，无真机也能完整联调
- 💻 **跨平台**：Windows / Linux / macOS（Python 3.8+）

## 🚀 快速开始

**安装依赖**：

```bash
pip install -r requirements.txt
```

**启动服务**：

```bash
# Linux/macOS（USB 访问可能需要 sudo）
python3 app.py

# Windows
python app.py
```

访问 http://localhost:8080 （端口可用 `PORT` 环境变量修改）。

**环境变量**（可选）：

| 变量 | 默认 | 说明 |
|------|------|------|
| `PORT` | `8080` | 服务端口 |
| `HOST` | `127.0.0.1` | 绑定地址；局域网访问需显式 `HOST=0.0.0.0` |
| `AUTH_TOKEN` | 空 | 设置后 `/api/*` 需携带 `X-Auth-Token`；浏览器用 `?token=...` 打开 |
| `MAX_UPLOAD_MB` | `2048` | 上传恢复包大小上限（MB） |
| `CORS_ORIGINS` | 空 | 额外允许的跨域来源（逗号分隔）；默认同源 |

## 📖 使用流程

1. **扫描设备**：点击"扫描设备"，USB 与本机 TCP Fastboot 设备自动列出；网络设备可手动输入 `IP:端口` 连接
2. **上传恢复包**：选择 `.zip` 恢复包（或点击"生成测试包"快速体验）
3. **核对设备**：确认设备型号/序列号与目标设备一致
4. **开始烧录**：按恢复包步骤逐个分区烧录，进度条与日志实时显示
5. **完成**：全部步骤成功后设备自动重启（可选步骤失败会记录但不中止）

## 📦 恢复包格式

恢复包是一个 zip 文件，必须包含 `manifest.json`：

```json
{
  "device": "TestBoard",
  "version": "1.0.0",
  "description": "示例恢复包",
  "steps": [
    { "partition": "uboot",  "file": "uboot.bin",  "required": true,
      "sha256": "9f2c...（可选，64位十六进制）" },
    { "partition": "boot",   "file": "boot.img",   "required": true },
    { "partition": "system", "file": "system.img", "required": false }
  ]
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `device` | ✅ | 目标设备型号标识 |
| `version` | ✅ | 固件版本 |
| `description` | ❌ | 描述信息 |
| `steps[].partition` | ✅ | 目标分区名（boot/system/recovery 等） |
| `steps[].file` | ✅ | zip 内镜像文件名（必须真实存在于包内） |
| `steps[].required` | ❌ | 默认 `true`；`true` 时该步失败将中止整个烧录 |
| `steps[].sha256` | ❌ | 镜像 sha256；提供时烧录前校验，不匹配中止任务（防篡改/损坏） |

## 🛠️ API 接口

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/scan` | GET | 扫描 USB + TCP 设备（`?hosts=` 可附加探测主机） |
| `/api/device-info` | POST | 获取设备变量（`device_id`） |
| `/api/upload-pkg` | POST | 上传恢复包 zip，返回解析后的步骤列表 |
| `/api/create-test-pkg` | POST | 生成测试用恢复包 |
| `/api/flash` | POST | 启动异步烧录任务，返回 `task_id` |
| `/api/flash/progress/<task_id>` | GET | 轮询烧录进度（步骤状态/日志/错误） |
| `/api/flash/cancel/<task_id>` | POST | 请求取消烧录任务（步骤间隙生效） |
| `/api/flash/retry/<task_id>` | POST | 从第一个未完成步骤重开任务 |
| `/api/flash/report/<task_id>` | GET | 下载烧录报告（JSON） |

## 🔌 Fastboot 协议实现

遵循 [AOSP Fastboot 协议规范](https://android.googlesource.com/platform/system/core/+/master/fastboot/README.md)：

- **命令集**（协议 v0.4）：`getvar:` / `download:` / `flash:` / `erase:` / `reboot` 等
- **USB 传输**：调用 fastboot 二进制（查找 `bins/` 内置工具，回退系统 PATH）
- **TCP 传输**（TCP Protocol v1）：`FB01` 4 字节握手 + `[8 字节大端长度][payload]` 帧格式，默认端口 5554

## 🧪 无真机测试（mock 设备）

```bash
# 启动模拟 Fastboot TCP 设备（默认 5554 端口）
python3 mock_fastboot.py 5554 --serial MYBOARD-001 --product MyBoard
```

- Web 界面扫描即可发现 `tcp:127.0.0.1:5554`
- 烧录收到的镜像会写入 `flashed_images/` 目录供检查
- 支持模拟任意分区烧录与设备变量查询

## 🏗️ 项目结构

```
uboot-recovery/
├── app.py                    # Flask 后端（API + 异步烧录任务）
├── index.html                # Web 前端（原生 JS，深色主题）
├── mock_fastboot.py          # Fastboot TCP 模拟设备（测试用）
├── build.py                  # PyInstaller 打包脚本
├── core/
│   ├── discovery.py            # 设备发现（USB/TCP 探测 + ARP MAC + 缓存）
│   ├── fastboot_tcp.py         # Fastboot TCP 客户端（TCP Protocol v1）
│   ├── fastboot_usb.py       # Fastboot USB 封装（fastboot 二进制）
│   └── recovery_pkg.py       # 恢复包解析（zip + manifest.json）
├── recovery_packages/        # 上传的恢复包存放目录
├── flashed_images/           # mock 模式下收到的镜像输出
├── requirements.txt
├── BUILD.md                  # 打包说明
└── README.md
```

## 📝 注意事项

### Linux 用户
- USB 访问可能需要 sudo，或配置 udev 规则：
```bash
# /etc/udev/rules.d/51-android.rules
SUBSYSTEM=="usb", ATTR{idVendor}=="18d1", MODE="0666", GROUP="plugdev"
```

### Windows 用户
- 首次运行可能被防火墙拦截，请允许
- USB 烧录需确保 fastboot 驱动可用（通常 Android 设备自带）

### 设备要求
- 设备需进入 Fastboot 模式（通常开机按特定组合键，或 `reboot bootloader`）
- 网线形态需设备端配置静态 IP，且主机可达（同一网段或直连）

## 🐛 故障排除

**设备未识别**：
- USB：检查连接与模式（`fastboot devices` 验证）；Linux 检查 `lsusb` 与权限
- 网络：确认 IP/端口正确（默认 5554）、防火墙放行、设备已进入 fastboot

**烧录失败**：
- 确认恢复包 `manifest.json` 分区名与设备匹配
- 查看任务日志中的分步错误信息
- 必选分区失败会中止，可选分区失败仅记录

## 🗺️ 路线图（计划中，尚未实现）

- **直连网线引导**：检测"链路 UP 无匹配子网"并引导配置主机 IP（设计见 docs/DISCOVERY.md §3.3）
- **双通道切换**：同一设备 USB + 网络同时在线时手动切换烧录通道
- **三平台打包产物验证**：独立可执行文件的 CI 产出与冒烟测试（fastboot 下载脚本已提供）

## 🤝 贡献

欢迎提交 Issue 和 Pull Request！

## 📄 许可证

MIT License

## 🔗 相关资源

- [AOSP Fastboot 协议规范](https://android.googlesource.com/platform/system/core/+/master/fastboot/README.md)
- [U-Boot Documentation](https://u-boot.readthedocs.io/)

---

**⚠️ 免责声明**: 本工具仅供学习和开发使用，烧录固件有风险，请确保了解操作后果。作者不对设备损坏负责。
