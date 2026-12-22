# 架构说明

eNSP Clone 由 Windows 桌面端、WSL2/Linux 后端以及两类设备运行时组成。

```text
Windows 11 桌面端 (desktop/, Tkinter)
        │ HTTP / WebSocket
        ▼
WSL2 Linux 后端 (clone/app, FastAPI + Uvicorn)
        ├── Docker Engine ──► 设备容器（镜像由使用者提供）
        ├── 软件交换/命令树模拟（VRP 风格 CLI、VLAN、WLAN/AC/AP 等）
        ├── QEMU/KVM ───────► 真实镜像设备（可选，镜像由使用者提供）
        └── 拓扑存储、抓包、内存预算与状态查询
```

## 组件职责

| 组件 | 位置 | 说明 |
|---|---|---|
| 桌面端 | `desktop/` | 拓扑画布、设备货架、控制台、打印 / 抓包界面、WSL 运行时管理、PyInstaller 打包 |
| 后端 API | `clone/app/` | FastAPI 应用（`app.main:app`）：设备驱动、Docker 与 QEMU 生命周期、内存预算、Profile、拓扑 / 场景 API |
| 命令树引擎 | `clone/vrp_cmdtree/` | VRP 命令树引擎、规格与测试源码（公开快照不含命令树数据） |
| Web 辅助界面 | `clone/web/` | 浏览器端辅助界面；`vendor/` 为 xterm.js 5.5.0 与 FitAddon 0.10.0（MIT） |
| 运维脚本 | `clone/scripts/` | Linux / WSL2 环境准备与回归脚本 |
| 安装器 | `installer/` | Windows 在线 / 离线安装器、卸载器、Release 分卷构建与校验工具 |
| 质量与治理工具 | `tools/` | Profile 同步、兼容性 / 治理检查、统一测试、文档链接检查、安全扫描、发布验证 |

## 后端关键模块

| 文件 | 作用 |
|---|---|
| `clone/app/main.py` | FastAPI 入口：`/api/state`、`/api/health`、`/api/stats`、`/api/devices/...`、`/api/links`、`/api/scenario/export` / `import`、`/ws/console/{dev_id}` 等 |
| `clone/app/driver.py` | 设备驱动：Docker 容器与 QEMU/KVM 生命周期、状态、端口、内存预算 |
| `clone/app/vswitch.py` / `wlan.py` / `ops_switch.py` / `ops_ac.py` | 软件交换、WLAN 与设备操作模拟 |
| `clone/app/cmdtree_svc.py` | 命令树服务：把命令树挂到设备命令处理上 |
| `clone/app/profiles.py` | 设备 Profile 声明与管理 |
| `clone/app/store.py` | 拓扑数据持久化（默认 `topology.json`，目录可用 `ENS_CLONE_DATA` 覆盖） |
| `clone/app/qemu_runtime.py` | 可选 QEMU/KVM 运行时（`qemu_ne40e`、`qemu_ce`、`qemu_s5700`） |

## 运行模式

- **完整模式**：需要 WSL2 + Docker Engine（及真实镜像路径所需的 QEMU/KVM）；设备镜像与命令树数据由使用者自行准备。
- **Demo 模式**（`ENS_CLONE_DEMO=1`）：不启动容器，用于查看界面与调试后端；公开源码快照因缺少私有命令树 / 证据数据，体验不完整。

## 测试与质量门禁

```bash
python3 tools/run_tests.py          # 统一测试入口（自动跳过缺少私有数据的门禁并说明原因）
python3 tools/run_tests.py --ui     # 额外桌面界面冒烟（Windows）
python3 tools/security_scan.py      # 高置信度密钥 / 令牌 / 私钥扫描
```

CI（`.github/workflows/ci.yml`）在每次 push / PR 上运行 Linux 检查与 Windows 桌面构建。

## 数据边界

以下内容不在公开仓库中分发：设备固件与镜像、厂商命令树 / 帮助快照、原始 Golden Session 证据、
大型安装包 payload、用户数据与缓存。详见 [README](../README.md) 的“仓库范围与数据边界”。
