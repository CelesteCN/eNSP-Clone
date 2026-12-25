# AC6508 真机只读 CLI 续采样本（2026-12-25）

本目录是 2026-12-25 对同一台真实华为 AC6508 无线控制器继续做只读 Console 采样得到的脱敏原始回显，用于补充 2026-12-23 首轮样本（见 [`../ac6508-2026-12-23/`](../ac6508-2026-12-23/)）。不包含固件、设备镜像、完整命令树/帮助快照或私有证据仓库内容。

> English: Sanitized, read-only CLI transcript samples captured from the same real Huawei AC6508 running VRP 5.170 (AC6508 V200R022C00SPC100) on 2026-12-25. Default/unconfigured state only. No firmware, device images, credentials, IP/MAC addresses or organization identifiers are included.

## 采集环境与边界

- 设备：AC6508；软件版本：`VRP (R) software, Version 5.170 (AC6508 V200R022C00SPC100)`；SDRAM 4096 MB；Flash 1024 MB。
- 方式：Windows 串口 COM3（USB-SERIAL CH340），9600 8N1，通过 MobaXterm 会话操作。
- 时间：2026-12-25 12:22–12:32 +08:00。
- 状态：默认空配置；AP 数 0、VAP 数 0、Station 数 0；结束时停留在 `<AC6508>` 用户视图，未改配置。
- 边界：仅执行用户视图 `display` 查询、`?` 帮助查看和分页按键；未进入配置视图，未执行配置写入、`save`、`reset`、`reboot`、升级或固件/镜像读取。
- 脱敏：已检查原始文本，不含 IP 地址、MAC 地址、账号密码、序列号或学校/机构名称。
- 采集说明：`display ap-type all` 与 `display vlan 1` 的分页已按空格翻到末尾，回显完整；所有文件保留 CRLF 字节。校验值见 [`SHA256SUMS.txt`](SHA256SUMS.txt)，结构化清单见 [`manifest.json`](manifest.json)。

## 证据范围

本目录属于真实设备只读采样样本，可用于核对默认态 CLI 输出格式和帮助文字，不等同于完整兼容性验收。本次补全了 2026-12-23 未采全的 `display vap-profile all` 与 `display ap-type all`；配置态（AP/VAP/STA/已配置模板与地址池）输出仍未采集，因为未做任何配置写入。

## 文件索引

| 文件 | 命令/内容 | 说明 |
| --- | --- | --- |
| `raw/24-display-vap-profile-all.txt` | `display vap-profile all` | 表头与 `default` 行，`Total: 1` |
| `raw/25-display-ap-type-all.txt` | `display ap-type all` | 完整分页输出，137 项 AP 型号，`Total: 137` |
| `raw/26-display-ap-type-all-no-more-error.txt` | `display ap-type all \| no-more` | 真机返回 `Too many parameters found at '^' position.` |
| `raw/27-display-vlan-1.txt` | `display vlan 1` | 汇总行 + `Untagged Port`、`Active Untag Port`、`Interface / Physical` 详细表 |
| `raw/28-display-vlan-2-not-found.txt` | `display vlan 2` | `Error: The VLAN does not exist.`（不带编号） |
| `raw/29-display-ip-pool-name-test-not-found.txt` | `display ip pool name test` | `Info: This pool does not exist.` |
| `raw/30-display-ip-pool-help.txt` | `display ip pool ?` | 帮助：`interface`、`name`、`|`、`<cr>` |
| `raw/31-display-ssid-profile-no-arg-error.txt` | `display ssid-profile` | 无参返回 `Incomplete command` |
| `raw/32-display-vap-profile-no-arg-error.txt` | `display vap-profile` | 无参返回 `Incomplete command` |
| `raw/33-display-security-profile-no-arg-error.txt` | `display security-profile` | 无参返回 `Incomplete command` |
| `raw/34-display-ap-help.txt` | `display ap ?` | 完整 AP 子命令帮助 |
| `raw/35-display-radio-help.txt` | `display radio ?` | 选项：`all`、`ap-group`、`ap-id`、`ap-name`；无参报错 |
| `raw/36-display-port-vlan-help.txt` | `display port vlan ?` | 选项：`Ethernet`、`GigabitEthernet`、`XGigabitEthernet`、`active`、`|`、`<cr>` |
| `raw/37-display-ap-by-state-help.txt` | `display ap by-state ?` | 状态列表：正常/故障/空闲/配置/下载等 13 项（不是 online/offline） |
| `raw/38-display-ap-online-fail-record-help.txt` | `display ap online-fail-record ?` | 选项：`all`、`mac` |
| `raw/39-display-vap-profile-help.txt` | `display vap-profile ?` | 选项：`all`、`name` |
| `raw/40-display-ssid-profile-help.txt` | `display ssid-profile ?` | 选项：`all`、`name` |
| `raw/41-display-security-profile-help.txt` | `display security-profile ?` | 选项：`all`、`name` |
| `raw/42-display-ap-group-help.txt` | `display ap-group ?` | 选项：`all`、`name` |
| `raw/43-display-ap-type-help.txt` | `display ap-type ?` | 选项：`all`、`attributes`、`id`、`type`、`undefined` |
| `raw/44-display-station-help.txt` | `display station ?` | 只读帮助：`all`、`ap-group`、`ap-id`、`ap-name`、`assoc-info` 等 21 项 |
| `raw/45-display-vap-help.txt` | `display vap ?` | 选项：`all`、`ap-group`、`ap-id`、`ap-name`、`create-fail-record`、`ssid` |
| `raw/46-display-layer2-unsupported.txt` | `display layer2` | 真机返回 `Unrecognized command` |
| `raw/47-display-clock.txt` | `display clock` | 时间、星期、时区格式 |
| `raw/48-display-stp-brief.txt` | `display stp brief` | 表头 `MSTID Port Role STP State Protection`，默认无数据行 |
| `raw/49-display-ap-group-name-test-not-found.txt` | `display ap-group name test` | `Info: The AP group does not exist.` |
| `raw/50-display-vap-profile-name-test-not-found.txt` | `display vap-profile name test` | `Info: The VAP profile does not exist.` |
| `raw/51-display-ssid-profile-name-test-not-found.txt` | `display ssid-profile name test` | `Info: The SSID profile does not exist.` |
| `raw/52-display-security-profile-name-test-not-found.txt` | `display security-profile name test` | `Info: The security profile does not exist.` |

## 主要观察

- `display vap-profile all` 是参数化列表查询：default 行 `default direct service VLAN 1 - -/- -/- 5.5/6/6 0 HUAWEI-WLAN`，`Total: 1`。
- `display ap-type all` 完整返回 137 个 AP 型号项，ID 不连续；`| no-more` 不被 AC6508 接受，Console 上需要分页翻页。
- `display vlan 1` 除 VLAN 汇总行外，还会列出 12 个物理口的 Untagged/Active 列表与接口物理状态（默认全部 DOWN）；不存在 VLAN 的报错不带编号。
- 不存在的地址池、AP 组、VAP/SSID/security 模板均使用 `Info: ... does not exist.` 且不带对象名。
- `display ssid-profile`、`display vap-profile`、`display security-profile` 无参数时返回 `Incomplete command`，必须带 `all` 或 `name <name>`。
- `display layer2` 在 AC6508 上返回 `Unrecognized command`。

## 未覆盖范围

- 配置态回显：AP 上线、VAP/STA 有数据、已配置模板与地址池、已配置 VLAN/接口 IP 等；本次保持默认空配置，未做配置实验。
- `display wlan all` / `display wlan 1` 真机不支持，相关报错见 2026-12-23 样本。
