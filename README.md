# U-Boot Recovery Tool

基于Web的嵌入式设备恢复工具，支持Fastboot和ADB协议进行固件烧录。

![License](https://img.shields.io/badge/license-MIT-blue.svg)
![Python](https://img.shields.io/badge/python-3.8+-blue.svg)

## ✨ 特性

- 🚀 **双协议支持**: Fastboot（优先）+ ADB（备选）
- 🌐 **Web界面**: 浏览器操作，VSCode深色主题
- 🔌 **多连接方式**: USB + 网络ADB
- 🌍 **国际化**: 中文/英文界面切换
- 📦 **独立打包**: 内置ADB/Fastboot工具，无需额外安装
- 💻 **跨平台**: Windows/Linux/macOS

## 🎯 使用场景

- 嵌入式设备固件恢复
- U-Boot模式下的分区烧录
- Android设备Fastboot刷机
- 设备调试和Shell交互

## 📸 功能预览

### Fastboot烧录
- 自动扫描USB/网络设备
- 文件上传（.bin/.img）
- 分区选择和烧录
- 实时进度显示

### ADB Shell
- 持久Shell会话
- 交互式终端
- 命令历史记录
- 目录状态保持

## 🚀 快速开始

### 方式一：直接运行（开发模式）

**环境要求**:
- Python 3.8+
- pip

**安装依赖**:
```bash
pip install -r requirements.txt
```

**启动服务**:
```bash
# Linux/macOS (可能需要sudo访问USB)
sudo python3 app.py

# Windows
python app.py
```

访问: http://localhost:8080

### 方式二：使用打包版本

查看 [BUILD.md](BUILD.md) 了解如何打包和使用可执行文件。

## 📖 使用说明

### 1. 扫描设备
点击"扫描USB设备"按钮，工具会自动识别：
- Fastboot设备（显示蓝色标签）
- ADB设备（显示绿色标签）

### 2. Fastboot烧录流程
1. 选择Fastboot设备
2. 上传固件文件（.bin/.img）
3. 选择目标分区（boot/system/recovery等）
4. 点击"开始烧录"
5. 等待进度条完成

### 3. ADB Shell使用
1. 选择ADB设备
2. 输入`shell`进入设备Shell
3. 执行命令（支持cd、ls等）
4. 输入`exit`退出Shell

### 4. 网络ADB连接
```bash
# 在设备上启用网络ADB
adb tcpip 5555

# 在工具中连接
输入设备IP: 192.168.1.100:5555
点击"连接网络设备"
```

## 🏗️ 项目结构

```
uboot_recovery/
├── app.py                    # Flask后端服务
├── index.html                # Web前端界面
├── mock_fastboot.py          # Fastboot TCP测试服务器
├── requirements.txt          # Python依赖
├── download_adb.py           # ADB/Fastboot工具下载脚本
├── build.py                  # PyInstaller打包脚本
├── recovery_packages/        # 上传的固件文件
├── flashed_images/           # 烧录测试输出（mock模式）
├── README.md                 # 本文件
├── BUILD.md                  # 打包说明
└── .gitignore
```

## 🔧 技术栈

**后端**:
- Flask (Web框架)
- Flask-CORS (跨域支持)
- subprocess (ADB/Fastboot调用)
- socket (Fastboot TCP协议)

**前端**:
- 原生JavaScript (无框架依赖)
- VSCode Monaco主题
- 响应式布局

**打包**:
- PyInstaller (生成独立可执行文件)

## 🛠️ 开发指南

### API接口

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/scan` | GET | 扫描Fastboot/ADB设备 |
| `/api/connect` | POST | 连接网络ADB设备 |
| `/api/upload` | POST | 上传固件文件 |
| `/api/flash` | POST | 烧录设备 |
| `/api/shell-start` | POST | 启动Shell会话 |
| `/api/shell-exec` | POST | 执行Shell命令 |
| `/api/shell-stop` | POST | 停止Shell会话 |
| `/api/get-partitions` | POST | 获取设备分区列表 |
| `/api/get-device-info` | POST | 获取设备信息 |

### Fastboot协议实现

工具实现了完整的Fastboot TCP协议：
- 握手: `FB01` → `OKAY`
- 命令: `getvar:`, `download:`, `flash:`
- 响应: `OKAY<msg>`, `FAIL<error>`, `DATA<size>`

### 测试Fastboot服务器

```bash
# 启动测试服务器（监听5554端口）
python3 mock_fastboot.py

# 在Web界面中会自动识别为 tcp:127.0.0.1:5554
```

## 📝 注意事项

### Linux用户
- USB访问可能需要sudo权限
- 或配置udev规则：
```bash
# /etc/udev/rules.d/51-android.rules
SUBSYSTEM=="usb", ATTR{idVendor}=="18d1", MODE="0666", GROUP="plugdev"
```

### Windows用户
- 首次运行可能被防火墙拦截，请允许
- 确保已安装USB驱动（通常Android设备自带）

### 设备要求
- 设备需进入Fastboot模式或ADB模式
- Fastboot: 通常在U-Boot启动时按特定按键
- ADB: 设备需启用USB调试

## 🐛 故障排除

**设备未识别**:
- 检查USB连接
- 确认设备已进入Fastboot/ADB模式
- Linux: 检查权限 `lsusb` 和 `adb devices`

**烧录失败**:
- 确认分区名称正确
- 检查文件格式（.bin/.img）
- 查看日志输出

**网络连接失败**:
- 确认设备IP和端口
- 检查防火墙设置
- 确保设备已启用网络ADB

## 🤝 贡献

欢迎提交Issue和Pull Request！

## 📄 许可证

MIT License

## 🔗 相关资源

- [Android Fastboot Protocol](https://android.googlesource.com/platform/system/core/+/master/fastboot/README.md)
- [ADB Protocol](https://android.googlesource.com/platform/packages/modules/adb/+/refs/heads/master/OVERVIEW.TXT)
- [U-Boot Documentation](https://u-boot.readthedocs.io/)

## 📧 联系方式

如有问题或建议，请提交Issue。

---

**⚠️ 免责声明**: 本工具仅供学习和开发使用，烧录固件有风险，请确保了解操作后果。作者不对设备损坏负责。
