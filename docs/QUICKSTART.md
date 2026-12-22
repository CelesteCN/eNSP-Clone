# 快速开始

本文只讲最短路径；完整说明见 [README](../README.md)。

## 1. 安装（推荐）

1. 打开 [Releases](https://github.com/CelesteCN/eNSP-Clone/releases) 页面，只下载 `eNSP-Clone-Setup.exe`。
2. 双击运行。安装器会检查 Windows 11 x64、磁盘空间和虚拟化 / WSL 状态；需要时会请求管理员权限启用 Windows 功能，并提示重启后自动续跑。
3. 安装器从同一 Release 自动下载 `eNSP-Clone-Payload.part001` ～ `part003`，
   支持断点续传、失败重试、逐分卷与整包 SHA-256 校验、磁盘空间检查和失败回滚。
4. 安装完成后启动桌面端即可使用；不需要手工安装 Ubuntu、WSL、VMware。

> 离线安装：把 `eNSP-Clone-Setup.exe` 和 `eNSP-Clone-Payload.dat` 放在同一目录运行，
> 或显式加 `--offline`。

可选校验附件：`manifest.json`、`SHA256SUMS.txt`、`THIRD_PARTY_LICENSES.zip`。

## 2. 系统要求

- Windows 11 x64，开启硬件虚拟化（VT-x / AMD-V）。
- WSL2 与 Linux 发行版；Docker 设备路径需要 WSL2 中安装 Docker Engine 并以 root 运行后端。
- 使用真实镜像（KVM）路径时，WSL2 需要可用的 `/dev/kvm`、`qemu-system-x86_64`、`qemu-img`。
- 后端 / 桌面统一验证版本为 Python 3.14。
- 设备镜像与命令树数据需要使用者自行按合法授权准备，仓库不附带。

## 3. 从源码运行（开发）

### 桌面端（Windows）

```bat
cd desktop
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
build.bat
```

产物：`desktop\dist\eNSP-Clone.exe`。

### 后端（WSL2 / Linux）

```bash
cd clone
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock.txt
sudo ENS_CLONE_DATA=/var/lib/ensp-clone \
  .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8010
```

只看界面 / 开发调试（不启动容器）：

```powershell
$env:ENS_CLONE_DEMO = "1"
$env:ENS_CLONE_DATA = "$env:TEMP\ensp-clone-demo"
uvicorn app.main:app --port 8010
```

> 公开源码快照不包含私有命令树 / 证据与设备镜像，不能独立运行完整实验；
> demo 模式用于查看界面与后端接口，完整功能请用 Release 安装包。

## 4. 运行测试

```bash
python3 tools/run_tests.py          # 语法 / 依赖边界 / 公开文档 / 后端冒烟 / 可用单元测试
python3 tools/run_tests.py --ui     # 额外运行桌面端界面冒烟（Windows）
python3 tools/security_scan.py      # 高置信度密钥 / 令牌 / 私钥扫描
```

缺少依赖或私有夹具的步骤会自动跳过并给出原因。

## 下一步

- [常见问题 FAQ](FAQ.md)
- [架构说明](ARCHITECTURE.md)
- [设备兼容性证据标准](DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md)
- [贡献指南](../CONTRIBUTING.md)
- [变更记录](../CHANGELOG.md)
