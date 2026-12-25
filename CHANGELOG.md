# 变更记录（Changelog）

本项目采用 [语义化版本](https://semver.org/lang/zh-CN/)。
每个正式版本同时在 GitHub Releases 发布完整说明。

## [未发布]

### 修复与对齐

- **AC6508 真机回显对齐**（依据公开的 2026-12-23 / 2026-12-25 只读采集样本）：
  - `display port vlan` 默认 12 个物理口（GE0/0/1–10 + XGE0/0/1–2）为 `hybrid` / PVID 1；
  - `display vlan` 与 `display vlan 1` 采用 AC6508 汇总表和 `Untagged Port` / `Active Untag Port` / `Interface Physical` 详情；不存在的 VLAN 返回 `Error: The VLAN does not exist.`；
  - `display ip pool` 默认输出 `IP address Statistic` 统计，`display ip pool name <不存在>` 返回 `Info: This pool does not exist.`；
  - 默认 SSID / 安全 / VAP / AP 组模板及 `display ... all` 表格式对齐真机；无参 profile 查询返回 `Incomplete command`，模板不存在返回对应 `Info` 提示；
  - `display wlan all` / `display wlan <id>` 标记为 AC6508 不支持，`display radio all` 改为 AP 射频运行状态表。
- **桌面端终端外观改进**：会话窗口采用暖石墨深色窗框与暖白等宽文字，语法高亮改为低饱和语义色（提示符、地址、链接、错误、警告、成功），ANSI 回显色同步收敛；移除花哨的蓝灰分层与装饰色条，蓝色只表示当前标签，旧默认纯黑/亮灰设置自动迁移且不覆盖自定义颜色；保留深色自绘滚动条、终端留白与 UTF-8 尺寸显示。
- **低内存**：路由器容器就绪和停止后自动回收 WSL 干净页缓存，降低 Windows 侧 `vmmemWSL` 占用；只回收干净缓存，不停止设备、不改配置。
- **测试**：新增 AC6508 12 月 25 日回显对齐用例；桌面冒烟增加终端外观、配色令牌与旧设置迁移检查。

### 已知限制

- 有 AP/STA 在线的动态表格与配置后地址池统计仍为本地近似；M7 / DEF-010 / M9 结论不变。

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
