# eNSP Clone

面向 Windows 的网络仿真实验桌面项目（目标形态是未来可独立安装的 Windows 应用；当前公开源码运行仍需 WSL2/Linux 后端环境，详见“系统要求”）：在本地拓扑画布中放置设备、启动设备控制台、配置 VRP 风格的命令行，并用较低的资源开销完成网络实验。项目由 Tkinter 桌面端、FastAPI 后端、Docker 设备编排、软件交换机/命令树模拟与可选的 QEMU/KVM 真实镜像运行时组成。

> **非官方声明**：本项目是独立开源项目，与华为技术有限公司及其关联公司无任何关联，未获其赞助、授权或认可。eNSP、VRP、Huawei 等名称、商标和产品归各自权利人所有，本文提及仅用于说明兼容对象。本项目不包含、不提供任何厂商固件、设备镜像、专有文档或绕过授权的工具。

## 当前状态

- **已完成阶段**：M0 基线、M1/M2 DSL 审计与扩展、M3 视图状态、M4 命令注册、M5 配置/运行时边界、M6 Profile 治理、M8 旧路径退役。
- **M7 测试体系与 Golden Session**：状态为**待复核**。机检覆盖 **5/7**（AR6700、NE40E、CE6800、S5700、AC6605），其中严格完整真实镜像证据为 **4/7**（NE40E、CE6800、S5700、AC6605；AR6700 保留部分通过，不计入严格真实设备验证）。
- **DEF-010 阶段性验收豁免（ADR-014 / W-002）**：AirEngine 9700 真实设备兼容性**仍未验证**，USG6000F 与 USG6306F 的型号映射**仍待确认**；DEF-010 状态为 `Deferred`，不阻塞项目推进，但**不改变门禁与验证事实**。相关门禁仍报告 `INCOMPLETE` 并以非零状态退出，不能把豁免写成真实设备验证通过。
- **M9 协议与数据平面**：未开始；部分命令当前只覆盖配置/语法层，逐条网络/转发行为断言仍未完成。
- **真实镜像（KVM）运行时**：`qemu_ne40e`、`qemu_ce`、`qemu_s5700` 支持按清单启动/停止、控制台、内存准入与资源统计；当前不接入拓扑连线与抓包，S5700 Web 串口控制台尚未实现。设备镜像和内核等资产需使用者自行准备。
- **公开仓库与源码状态**：本仓库源码已公开在 GitHub：[CelesteCN/eNSP-Clone](https://github.com/CelesteCN/eNSP-Clone)（**仅源码公开，尚未发布二进制安装包或设备镜像**）。许可证、社区协作文件、第三方许可证文本、CI/测试入口与公开快照审计已完成；桌面单文件程序与离线 ZIP 的源码构建配置已支持随附第三方许可证及 pyte 源码（可在“工具 → 许可证与第三方声明...”查看/导出）。命令树/帮助数据、原始 Golden Session 证据与设备镜像仍按负责人决定保留在私有仓库。

## 架构概览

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

## 仓库结构

| 路径 | 说明 |
|---|---|
| `desktop/` | Windows 桌面端：拓扑画布、设备货架、控制台、打印/抓包界面、WSL 运行时管理、PyInstaller 配置与资源生成脚本 |
| `clone/app/` | FastAPI 后端：设备驱动、Docker 与 QEMU 生命周期、内存预算、Profile、拓扑 API |
| `clone/vrp_cmdtree/` | VRP 命令树引擎、规格与测试源码；命令树/帮助快照是否随公开仓库分发待授权确认 |
| `clone/web/` | 浏览器端辅助界面源码；`vendor/` 包含已核对版本的 xterm.js 5.5.0 与 FitAddon 0.10.0（MIT）及其许可证 |
| `clone/scripts/` | Linux/WSL2 环境准备与回归脚本 |
| `installer/` | Windows 离线安装器与卸载器源码（不含安装包数据） |
| `tools/` | Profile 同步、兼容性/治理检查、统一测试、文档链接检查与安全扫描工具 |
| `THIRD_PARTY_LICENSES/` | 后端/桌面依赖与 Python/Tcl/Tk 的第三方许可证原文，以及 pyte 0.8.2 对应源码与替换构建说明 |
| `GOVERNANCE.md` / `TRADEMARK.md` | 项目治理、版本发布与商标/非官方声明 |
| `desktop/assets/` | 由仓库脚本确定性生成的设备图标、工具栏图标与光标 |
| `docs/` | 项目文档与治理记录（内部报告和原始证据默认不在公开快照中） |

## 仓库范围与数据边界

本仓库不包含以下内容，也不会通过 Git 强制添加或整目录打包：

- 设备固件、Docker 设备镜像、QEMU 镜像、内核镜像及离线安装包大型 payload；
- 原始 Golden Session 采集日志、厂商命令树/帮助快照及规格数据（负责人 2026-12-20 决定继续保留在私有治理/证据仓库）；
- 用户数据、实验拓扑、抓包文件、本地 PDF/ZIP、备份、`work/`、`dist/`、缓存与虚拟环境；
- `clone/web/vendor/` 中的第三方 xterm.js 文件为 MIT 许可，精确版本（xterm 5.5.0、addon-fit 0.10.0）与许可证原文已核对并随公开快照包含；详见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

使用者需要自行从合法来源准备设备镜像及相关数据，并遵守对应厂商与第三方许可。当前公开准备快照因此更偏向“原创源码可审计快照”，不等同于可直接运行的完整发行包。

## 系统要求

- Windows 11 x64，开启硬件虚拟化（VT-x / AMD-V）。
- WSL2 与 Linux 发行版；运行 Docker 设备路径需要 WSL2 内安装 Docker Engine 并以 root 运行后端。
- 使用真实镜像（KVM）路径时，WSL2 需要可用的 `/dev/kvm` 与 `qemu-system-x86_64`、`qemu-img`。
- Python 3.14 为当前后端与桌面端统一验证版本（后端验证环境 Python 3.14.4，桌面打包环境 Python 3.14.6；见 `THIRD_PARTY_NOTICES.md` 的组件版本）。
- 磁盘和内存取决于设备镜像数量；仓库不附带镜像，无法给出固定的最低内存保证。

> **当前运行要求与未来目标的差距**：当前公开源码的实际运行路径仍依赖 Windows 11 x64 + WSL2 与 Linux 发行版；Docker 设备路径需要 WSL2 内安装 Docker Engine 并以 root 运行后端，真实镜像（KVM）路径还需要 WSL2 内可用的 `/dev/kvm`、`qemu-system-x86_64` 与 `qemu-img`。桌面端在没有后端时可以进入离线草稿模式查看界面，但不能启动设备或运行真实网络实验。项目目标是通过未来的单一 Windows 离线安装包自动准备专用 WSL2 发行版与运行组件，让用户无需手工安装 Ubuntu、Docker、VMware 或配置 WSL2 环境；**该独立安装目标尚未在公开仓库交付，当前不能视为已经实现“免环境安装”**。设备镜像、命令树/Profile 数据仍需使用者按合法授权自行准备。

## 从源码构建桌面端

在 Windows 的 `desktop/` 目录准备虚拟环境（需要联网安装 Python 包）：

```bat
cd desktop
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
build.bat
```

产物为 `desktop\dist\eNSP-Clone.exe`。`desktop\requirements.txt` 固定了开发验证过的构建依赖版本；`desktop\build.bat` 会使用 `desktop\eNSP-Clone.spec` 收集 `assets/`、`print_job.ps1`、`offline_profiles.json` 以及第三方许可证与 pyte 源码。程序内“工具 → 许可证与第三方声明...”可查看并导出这些文件；也可用 `eNSP-Clone.exe --export-licenses=<目录>` 无界面导出完整许可证与 pyte 源码。

使用修改版 pyte 重新构建（LGPL-3.0 替换机制）：将环境变量 `ENSP_PYTE_SOURCE` 指向包含 `pyte/` 包的目录（或直接指向 `pyte` 包目录），再运行 `desktop\build.bat`。详见 [`THIRD_PARTY_LICENSES/README.md`](THIRD_PARTY_LICENSES/README.md)。

重新生成原创图标和光标（需要 Pillow）：

```bash
python desktop/make_dev_icons.py
python desktop/make_ui_icons.py
python desktop/make_cursor.py
python desktop/make_fiber_cursor.py
```

资源全部由脚本从零绘制，详见 [`desktop/assets/README.md`](desktop/assets/README.md)。

## 从源码运行后端（WSL2 / Linux）

后端必须在 Docker 守护进程所在 Linux 内核中运行，真实连接实验需要 root 权限：

```bash
cd clone
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock.txt
sudo ENS_CLONE_DATA=/var/lib/ensp-clone \
  .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8010
```

`clone/requirements.lock.txt` 是从已验证 WSL2 运行环境导出的完整版本锁定；`clone/requirements.txt` 保留最低版本范围供开发参考。

仅查看界面/开发调试时可在 Windows 使用演示模式（不启动容器）：

```powershell
$env:ENS_CLONE_DEMO = "1"
uvicorn app.main:app --port 8010
```

说明：完整运行需要命令树/Profile 数据与合法准备的设备镜像；当前公开快照未包含被排除的数据文件。仓库中的 `clone/scripts/setup_linux.sh` 是可选的 WSL2 环境准备脚本，执行前请先阅读脚本内容。

## 测试与检查

在仓库根目录可运行统一测试入口与安全检查（部分测试需要完整命令树数据/私有证据，公开快照会自动跳过并给出提示）：

```bash
# 语法编译、依赖边界、离线 Profile 同步与当前可用的检查/桌面单元测试
python3 tools/run_tests.py

# 包含界面冒烟（需要桌面显示环境与桌面依赖；Windows 本地/CI 使用）
python3 tools/run_tests.py --ui

# 高置信度密钥/令牌/私钥扫描
python3 tools/security_scan.py
```

完整私有仓库中还可按贡献指南运行 `clone/vrp_cmdtree/tests/test_all.py`、`tools/check_governance_docs.py` 等门禁；当前公开快照不包含这些数据/证据。
Golden Session / M7 门禁依赖私有证据数据；当前记录为机检 5/7、严格 real-image 4/7，`golden_session.py --gate` 仍为 `INCOMPLETE` 且退出码 1。该结果反映 DEF-010 的真实证据缺口，不得通过修改阈值或把 synthetic 样本写成真实验证来“变绿”。

## 当前已知限制

- AirEngine 9700 真实设备兼容性未验证；USG6000F 与 USG6306F 映射未确认（DEF-010 Deferred，W-002 豁免）。
- 真实镜像（KVM）设备目前只支持启停、控制台、内存准入与资源统计，不参与拓扑连线和抓包；拓扑连线与抓包针对 Docker/软件设备路径。
- 部分 VRP 命令只有配置/语法层实现，逐条 net/forwarding 断言由 M9 协议与数据平面阶段承接。
- 设备固件、镜像、命令树/帮助快照与原始证据不随本仓库分发；自行准备资产时需确保拥有合法使用权。
- **尚无公开的 Windows 独立安装包**：当前公开仓库只包含源码；从源码运行仍需按“系统要求”准备 WSL2/Linux 后端环境。正式二进制发布前仍需完成 pyte LGPL-3.0 最终合规确认与干净 Windows 11 安装/卸载回归；离线安装包与设备镜像均不在本仓库分发。

## 参与贡献

- 贡献指南：[`CONTRIBUTING.md`](CONTRIBUTING.md)
- 行为准则：[`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)
- 安全问题私密报告：[`SECURITY.md`](SECURITY.md)
- 设备兼容性证据标准：[`docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md`](docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md)
- 项目治理与发布规则：[`GOVERNANCE.md`](GOVERNANCE.md)
- 发布前检查与产物验证流程：[`RELEASING.md`](RELEASING.md)
- 商标与非官方声明：[`TRADEMARK.md`](TRADEMARK.md)
- 提交问题请使用 `.github/ISSUE_TEMPLATE/` 中的模板，不要在公开 Issue 中粘贴固件镜像、密码、许可证文件、个人路径或未脱敏抓包。

## 许可证

项目自身采用 **MIT License**，版权持有人为 `eNSP Clone contributors`（见 [`LICENSE`](LICENSE)）。第三方组件许可见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)，许可证原文见 [`THIRD_PARTY_LICENSES/`](THIRD_PARTY_LICENSES/README.md)。

## 安全与合规

- 请勿在 Issue、日志或提交中包含真实姓名、个人路径、设备镜像、厂商专有文档、账号信息或密钥。
- 安全漏洞请通过 [`SECURITY.md`](SECURITY.md) 描述的 GitHub Security Advisories 私密渠道报告；请勿公开提交利用细节。
- 如发现本仓库包含不应公开的素材、个人数据或第三方内容，请通过维护者的 GitHub 联系渠道私下反馈。
- 商标、命令树/设备数据、图标与第三方组件授权问题不构成法律意见；当前公开范围按项目负责人 2026-12-20 的决定执行（MIT 许可证、命令树与证据继续私有、项目名称不变）。
