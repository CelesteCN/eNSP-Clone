# 常见问题（FAQ）

## eNSP Clone 和华为 eNSP 是什么关系？

本项目是独立开源项目，与华为技术有限公司及其关联公司无任何关联，未获其赞助、授权或认可。
eNSP、VRP、Huawei 等名称与商标归各自权利人所有，本项目提及仅用于说明兼容对象。
详见 [TRADEMARK.md](../TRADEMARK.md)。

## 需要先装 VMware、eNSP 或 Ubuntu 吗？

不需要。安装器会检查并准备 WSL2 / 虚拟机平台与专用发行版；实验设备由 Docker（软件模拟设备）
或可选的 QEMU/KVM（真实镜像设备）承载。详见 [README](../README.md) 的“系统要求”与“安装”章节。

## 从源码 clone 下来为什么跑不起来？界面是空的？

公开源码快照**不包含**设备固件 / 镜像、厂商命令树 / 帮助快照和原始 Golden Session 证据
（见 README 的“仓库范围与数据边界”）。这些数据保留在私有治理 / 证据仓库。
需要完整体验请使用 GitHub Releases 的 `eNSP-Clone-Setup.exe`；
只想看界面可以用 demo 模式（`ENS_CLONE_DEMO=1`）。

## 设备镜像从哪里来？

仓库不提供任何厂商镜像。使用者需自行从合法来源准备，并遵守对应厂商与第三方许可。
QEMU/KVM 运行时支持按清单启动/停止 `qemu_ne40e`、`qemu_ce`、`qemu_s5700`，但镜像需要自己准备。

## 支持哪些设备 / 型号？

设备类型目录以 `clone/app/catalog.py` 与桌面端设备货架为准，包括路由器、交换机、PC、Cloud、
AP / STA / AC、USG 防火墙，以及 QEMU 真实镜像类型（NE40E、CE6800/S6800、S5700）。
兼容性的真实验证状态见 README 的“当前状态”和
[设备兼容性证据标准](DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md)。

## 支持哪些系统？

桌面端面向 Windows 11 x64。后端运行在 WSL2 或 Linux 中。
真实镜像路径还要求 WSL2 内可用 `/dev/kvm` 与 QEMU。

## 真实镜像（KVM）设备有什么限制？

目前支持按清单启动 / 停止、控制台、内存准入与资源统计；
**不参与拓扑连线与抓包**，S5700 的 Web 串口控制台尚未实现。

## 为什么有些命令只回显配置，不产生转发效果？

M9“协议与数据平面”尚未开始；部分 VRP 命令目前只覆盖配置 / 语法层。
详见 README 的“当前已知限制”。

## 数据保存在哪里？

拓扑数据默认保存在后端数据目录下的 `topology.json`，可用环境变量 `ENS_CLONE_DATA` 指定目录。
演示 / 调试时建议指向临时目录，避免污染真实数据。

## 遇到问题怎么反馈？

- 普通问题 / 功能建议：按 [Issue 模板](../.github/ISSUE_TEMPLATE/) 提交。
- 安全漏洞：按 [SECURITY.md](../SECURITY.md) 通过 GitHub Security Advisories 私密报告。
- 请勿在 Issue 中粘贴固件镜像、密码、许可证文件、个人路径或未脱敏抓包。

## 许可证是什么？

项目自身采用 MIT License，版权持有人为 `eNSP Clone contributors`，见 [LICENSE](../LICENSE)。
第三方组件许可见 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) 和
[THIRD_PARTY_LICENSES/](../THIRD_PARTY_LICENSES/README.md)。
