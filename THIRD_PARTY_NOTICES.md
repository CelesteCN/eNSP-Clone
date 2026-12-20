# 第三方组件声明 / Third-Party Notices

本文件汇总 eNSP Clone 源码及构建产物涉及的第三方组件。项目自身采用 **MIT License**（见根目录 `LICENSE`，Copyright (c) 2026 eNSP Clone contributors）；本文件仅列第三方组件声明。第三方许可证原文合集见 [`THIRD_PARTY_LICENSES/`](THIRD_PARTY_LICENSES/README.md)。

## 1. 后端运行时依赖（`clone/requirements.txt`）

| 组件 | 版本约束 | 用途 | 许可证 |
|---|---|---|---|
| FastAPI | `>=0.110` | HTTP API 框架 | MIT |
| Uvicorn | `>=0.29` | ASGI 服务器 | BSD-3-Clause |
| docker（docker-py） | `>=7.0` | Docker Engine API 客户端 | Apache-2.0 |
| websockets | `>=12` | WebSocket 支持 | BSD-3-Clause |
| Pydantic | FastAPI 传递依赖 | 数据模型校验 | MIT |
| Starlette | FastAPI 传递依赖 | Web 框架 | BSD-3-Clause |

完整锁定版本见 `clone/requirements.lock.txt`（从已验证的 WSL2 运行环境导出，包含传递依赖；运行环境为 Python 3.14.4）。对应许可证原文位于 `THIRD_PARTY_LICENSES/backend/`。

## 2. 桌面端运行时与打包组件

桌面端构建依赖锁定见 `desktop/requirements.txt`；第三方许可证原文位于 `THIRD_PARTY_LICENSES/desktop/`。

| 组件 | 开发验证版本 | 用途 | 许可证 |
|---|---|---|---|
| Pillow | 13.0.0 | 图标渲染、截图与打印预览 | MIT-CMU（HPND） |
| pyte | 0.8.2 | 终端屏幕状态解析 | LGPL-3.0 |
| websocket-client | 1.9.2 | WebSocket 客户端 | Apache-2.0 |
| wcwidth | 0.9.5 | 终端字符宽度计算（pyte 依赖） | MIT |
| Python / Tcl/Tk | 随 Python 环境 | 桌面运行时与 Tkinter | PSF License / Tcl/Tk License |

构建与打包工具（不随源码运行，但可能随 PyInstaller 产物包含引导程序）：

| 组件 | 开发验证版本 | 许可证 |
|---|---|---|
| PyInstaller | 6.22.3 | GPL-2.0-or-later，含允许构建并分发独立程序的 bootloader 例外 |
| pyinstaller-hooks-contrib | 2026.10 | GPL-2.0 / Apache-2.0（按文件） |
| altgraph | 0.17.5 | MIT |
| pefile | 2024.8.26 | MIT |
| pywin32-ctypes | 0.2.3 | BSD-3-Clause |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| setuptools | 84.2.1 | MIT |

注意：若以单文件可执行程序分发桌面端，需遵守 pyte 的 LGPL-3.0 条款（提供许可证文本及可替换/重链接方式），并随产物附带所有实际打包组件的许可证文本。本仓库已提供 `THIRD_PARTY_LICENSES/` 原文、未修改的 pyte 0.8.2 完整源码（`THIRD_PARTY_LICENSES/desktop/sources/pyte-0.8.2/`）与 [`替换/重链接说明`](THIRD_PARTY_LICENSES/README.md)。桌面单文件程序通过“工具 → 许可证与第三方声明...”提供查看与完整导出功能，也支持 `--export-licenses=<目录>` 无界面导出；设置 `ENSP_PYTE_SOURCE` 后运行 `desktop/build.bat` 可用修改版 pyte 重新构建。离线 ZIP 顶层也会附带 `THIRD_PARTY_NOTICES.md` 与 `THIRD_PARTY_LICENSES/`。最终二进制合规方式仍需由项目负责人或法务确认。

## 3. 前端内置组件（`clone/web/vendor/`）

以下文件与上游 npm 包逐字节一致（2026-12-20 通过 SHA-256 核对），随公开快照提供；许可证原文位于 `clone/web/vendor/` 同名 `.LICENSE.txt` 文件。

| 文件 | 上游包与版本 | SHA-256 | 许可证 |
|---|---|---|---|
| `xterm.js` | `@xterm/xterm@5.5.0` (`lib/xterm.js`) | `1f991ac3b4b283ebf96e60ae23a00a52765dd3a2e46fa6fdda9f1aab032f7495` | MIT |
| `addon-fit.js` | `@xterm/addon-fit@0.10.0` (`lib/addon-fit.js`) | `bdaefa370b1bfc42ee88d46fe6072400902a4d4b2d45cd93438dda9b23c97089` | MIT |
| `xterm.css` | `@xterm/xterm@5.5.0` (`css/xterm.css`) | `ba8e6985669488981ccf40c0cefe3aba80722cb6c92de7ad628b0bd717faf2b6` | MIT |
| `xterm-5.5.0.LICENSE.txt` | `@xterm/xterm@5.5.0` (`LICENSE`) | 随上游许可证保存 | MIT |
| `addon-fit-0.10.0.LICENSE.txt` | `@xterm/addon-fit@0.10.0` (`LICENSE`) | 随上游许可证保存 | MIT |

`xterm.css` 文件头保留了 xterm.js 与 term.js 版权声明；完整 MIT 许可证原文见 `clone/web/vendor/xterm-5.5.0.LICENSE.txt` 与 `clone/web/vendor/addon-fit-0.10.0.LICENSE.txt`。

## 4. 参考项目与设备数据

- `clone/vrp_cmdtree/README.md` 中列出的社区仓库仅作为调研线索记录；公开前需逐一核对是否存在代码或数据复用，并补充相应声明。
- 项目不包含、不分发设备固件、厂商镜像、厂商专有文档或原始 Golden Session 证据；使用者在合法授权范围内自行准备。设备模拟输出中出现的厂商名称、型号、版本与版权字样仅用于兼容性表现，相关商标与内容归其权利人所有。

## 5. 许可证文本

完整许可证文本已直接收录在 [`THIRD_PARTY_LICENSES/`](THIRD_PARTY_LICENSES/README.md)：`backend/` 覆盖 `clone/requirements.lock.txt` 的 20 个运行时组件，`desktop/` 覆盖桌面端运行时/构建组件、Python 3.14 与 Tcl/Tk 8.6，`desktop/sources/pyte-0.8.2/` 提供 pyte 0.8.2 对应源码与 `SHA256SUMS`；`clone/web/vendor/` 内含 xterm.js 与 FitAddon 的 MIT 许可证。桌面单文件程序内嵌同一许可证包（菜单“工具 → 许可证与第三方声明...”可查看/导出），离线 ZIP 顶层附带 `THIRD_PARTY_NOTICES.md` 与 `THIRD_PARTY_LICENSES/`；源码包或二进制发布物均应随附这些许可证文本，不要仅提供链接。
