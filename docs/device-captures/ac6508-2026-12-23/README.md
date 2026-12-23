# AC6508 只读 CLI 采集样本（2026-12-23）

本目录是 2026-12-23 对一台真实华为 AC6508 无线控制器进行只读 Console 采样得到的脱敏原始回显，用于对照 AC6508 V200R022C00SPC100 的默认输出格式。按维护者决定公开本次脱敏文本样本；不包含固件、设备镜像、完整命令树/帮助快照或私有证据仓库内容。

> English: Sanitized, read-only CLI transcript samples captured from a real Huawei AC6508 running VRP 5.170 (AC6508 V200R022C00SPC100) on 2026-12-23. Default/unconfigured state only. No firmware, device images, credentials, IP/MAC addresses or organization identifiers are included.

## 采集环境与边界

- 设备：AC6508；软件版本：`VRP (R) software, Version 5.170 (AC6508 V200R022C00SPC100)`；SDRAM 4096 MB；Flash 1024 MB。
- 方式：Windows 串口 COM3（USB-SERIAL CH340），9600 8N1，通过 MobaXterm 会话操作。
- 时间：2026-12-23 12:24–13:24 +08:00，分三轮采集。
- 状态：默认空配置；AP 数 0、VAP 数 0、Station 数 0。结束时停留在 `<AC6508>` 用户视图。
- 边界：仅执行 `display` 查询、`?` 帮助查看和视图切换；未执行任何配置写入、`save`、`reset`、`reboot`、升级或固件/镜像读取。
- 脱敏：已检查原始文本，不含 IP 地址、MAC 地址、账号密码、序列号或学校/机构名称；CAPWAP 的 PSK 字段由设备自身显示为 `******`，security-profile 中密钥字段为 `Empty` 或 `-`。

## 证据范围

本目录属于真实设备只读采样样本，可用于核对默认态 CLI 输出格式，不等同于完整兼容性验收。三轮采集的原始回显均按终端实际字符保存；`raw/` 下文件保留了原始 CRLF 字节，校验值见 [`SHA256SUMS.txt`](SHA256SUMS.txt)，结构化清单见 [`manifest.json`](manifest.json)。

## 文件索引

| 文件 | 命令/内容 | 说明 |
| --- | --- | --- |
| `raw/01-display-version.txt` | `display version` | 第一次采集开头含前一条输出的末尾片段 |
| `raw/02-display-device.txt` | `display device` | |
| `raw/03a`、`03b`、`03c-display-interface-brief.txt` | `display interface brief` | 终端分页分段采集，页边界可能有截断行 |
| `raw/04-display-ap-all.txt` | `display ap all` | 空表，`Total: 0` |
| `raw/05-display-vap-all.txt` | `display vap all` | 空表，`Total: 0` |
| `raw/06-display-station-all.txt` | `display station all` | 空表，`Total: 0 2.4G: 0 5G: 0 6G: 0` |
| `raw/07a`、`07b-display-capwap-configuration.txt` | `display capwap configuration` | 分页分段采集（`07b` 为前半段，`07a` 为后半段） |
| `raw/08-wlan-ap-auth-mode-help.txt` | `wlan` 视图下 `ap auth-mode ?` | 帮助选项：`mac-auth`、`no-auth`、`sn-auth` |
| `raw/09-display-current-configuration.txt` | `display current-configuration` | 默认空配置回显 |
| `raw/10-display-radio-all.txt` | `display radio all` | 空表，`Total:0` |
| `raw/11-display-port-vlan.txt` | `display port vlan` | 默认 12 个端口均为 `hybrid`/PVID 1（含两个 XGE 口） |
| `raw/12-display-vlan.txt` | `display vlan` | 默认 VLAN 1 表格 |
| `raw/13-display-ip-pool.txt` | `display ip pool` | 默认地址统计 |
| `raw/14-display-wlan-all-unsupported.txt` | `display wlan all` | 设备返回 `Unrecognized command` |
| `raw/15-display-wlan-1-unsupported.txt` | `display wlan 1` | 设备返回 `Unrecognized command` |
| `raw/16-display-ap-group-all.txt` | `display ap-group all` | 默认组 `default`，`Total: 1` |
| `raw/17-display-ap-all-session2.txt` | `display ap all` | 复核采集，仍为 `Total: 0`，内容与 `raw/04` 相同 |
| `raw/18-display-vap-profile-name-default.txt` | `display vap-profile name default` | 默认 VAP 模板 |
| `raw/19-display-ssid-profile-name-default.txt` | `display ssid-profile name default` | 默认 SSID 模板，SSID 为 `HUAWEI-WLAN` |
| `raw/20-display-security-profile-name-default.txt` | `display security-profile name default` | 默认安全模板 |
| `raw/21-display-ap-group-name-default.txt` | `display ap-group name default` | 默认 AP 组详细属性 |
| `raw/22-display-ssid-profile-all.txt` | `display ssid-profile all` | `default` 一项，`Total:1` |
| `raw/23-display-security-profile-all.txt` | `display security-profile all` | `default`、`default-wds`、`default-mesh`，`Total: 3` |

## 主要观察

- 默认配置状态只有 VLAN 1、`default` AP 组和默认模板；`display current-configuration` 含 HTTP/HTTPS、mDNS、STP、authentication-profile 等默认条目。
- AC6508 V200R022C00SPC100 不支持 `display wlan all` / `display wlan <id>`，两条命令均返回 `Unrecognized command found at '^' position.`。
- `display radio all` 输出的是 AP 射频运行状态表（含 `CH/BW`、`CE/ME`、`STA`、`CU`、`WM` 等字段），不是射频模板配置表。
- `display port vlan` 默认列出 12 个端口：`GigabitEthernet0/0/1`–`0/0/10` 和 `XGigabitEthernet0/0/1`–`0/0/2`，全部为 `hybrid` / PVID 1。
- `display vlan` 使用 `VLAN ID / Type / Status / MAC Learning / Broadcast/Multicast/Unicast Property` 列；`display ip pool` 默认输出 `IP address Statistic` 统计（`Total/Used/Idle/Expired/Conflict/Disabled`）。
- `display vap-profile`、`display security-profile`、`display ssid-profile` 在真机上需要 `name <name>` 或 `all` 参数；无参数时返回 `Incomplete command`。
- 串口 Console 上 `screen-length 0 temporary` 返回 `Error: The type of the included user interface must be VTY.`。

## 未采集成功的命令

- `display vap-profile all`：串口输入两次丢失首字符，未获得有效回显，因此不是真机否定该命令，只是未验证。
- `display ap-type all`：真机可用且会分页输出（显示到第 43 行后出现 `---- More ----`，按 Ctrl+C 退出分页后末尾为 `Total: 137`），因输出较长未保存完整文件。
