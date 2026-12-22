# 变更记录（Changelog）

本项目采用 [语义化版本](https://semver.org/lang/zh-CN/)。
每个正式版本同时在 GitHub Releases 发布完整说明。

## [1.0.0] - 2026-12-21

首个正式稳定版本。

### 新增

- **GitHub Releases 在线安装器** `eNSP-Clone-Setup.exe`：自动下载 3 个 Payload 分卷，
  支持 HTTP Range 断点续传（ETag / If-Range）、失败重试、逐分卷与整包 SHA-256 校验、
  内部条目校验和磁盘空间检查。
- **Windows 一键准备**：检测 Windows 11 x64、管理员权限、WSL / 虚拟机平台、虚拟化与磁盘空间；
  缺失时请求 UAC 启用 Windows 功能并安装随包 WSL MSI；需要重启时注册 RunOnce 自动续跑。
- **失败回滚**：安装失败清理未完成发行版与快捷方式并恢复 `.wslconfig`；升级失败恢复旧发行版备份。
- **离线安装兼容**：同目录放置 `eNSP-Clone-Payload.dat` 或加 `--offline` 仍可用。
- **统一应用图标与版本资源**：桌面 exe、窗口 / 任务栏、快捷方式与安装器统一使用新图标。
- **桌面端与后端**：拓扑画布、设备货架、控制台、命令行配置、打印与抓包入口；
  WSL2 + Docker 按需启动，内存预算管理。
- **第三方许可证合规**：`THIRD_PARTY_LICENSES.zip`（51 条目，含 pyte 0.8.2 对应源码与 SHA256SUMS）。

### 已知限制

- **M7 测试体系与 Golden Session**：状态待复核；机检覆盖 5/7，严格真实镜像证据 4/7，门禁仍为 `INCOMPLETE`。
- **DEF-010（Deferred）**：AirEngine 9700 真实设备兼容性未验证；USG6000F / USG6306F 映射待确认。
- **M9 协议与数据平面**：未开始；部分命令只覆盖配置 / 语法层。
- **可选 KVM 运行时**：仅支持按清单启停、控制台、内存准入与统计；不接入拓扑连线与抓包，S5700 Web 串口控制台未实现。
- **公开源码快照不独立可运行**：命令树 / 证据与设备镜像不随公开 Git 仓库分发。

[1.0.0]: https://github.com/CelesteCN/eNSP-Clone/releases/tag/v1.0.0
