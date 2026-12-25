"""AC 的配置与命令行（CAPWAP / WLAN 模板的简化实现）。

真正的 CAPWAP 是 AC 和 AP 之间跑 UDP 5246/5247 建隧道；无线在这个项目里
是模拟的，但保留同样的约束和同一套配置模型：

  * AC 要有 IP（Vlanif）、有 capwap source 接口，AP 才能上線；
  * ap auth-mode mac-auth 时，AP 的 MAC 必须在 AC 上离线导入；
  * AP 按 AP 组引用 VAP 模板，VAP 模板里决定 SSID、安全模板和业务 VLAN；
  * STA 关联到 AP 后，按 VAP 的业务 VLAN 拿地址。

配置落盘在 data/wlan/<ac_id>.json，随实验保存。
"""
from __future__ import annotations

import functools
import json
from pathlib import Path

from .cli_line import LineEditor
from .cli_svc import SvcMixin
from .cmdtree_svc import TreeMixin

DEFAULT_SSID = "HUAWEI-WLAN"

# 真机 AC6508 V200R022C00SPC100 只读采样的 display 输出（未配置状态）。
AC6508_VERSION_OUTPUT = "\n".join([
    "Huawei Versatile Routing Platform Software",
    "VRP (R) software, Version 5.170 (AC6508 V200R022C00SPC100)",
    "Copyright (C) 2011-2022 HUAWEI TECH CO., LTD",
    "Huawei AC6508 Router uptime is 0 week, 0 day, 0 hour, 12 minutes",
    "",
    "MPU 0(Master) : uptime is 0 week, 0 day, 0 hour, 12 minutes",
    "SDRAM Memory Size    : 4096    M bytes",
    "Flash Memory Size    : 1024    M bytes",
    "MPU version information :",
    "1. PCB      Version  : VER.D",
    "2. MAB      Version  : 1",
    "3. Board    Type     : AC6508",
    "4. CPLD0    Version  : 260",
    "5. BootROM  Version  : 1320",
])

AC6508_DEVICE_OUTPUT = "\n".join([
    "AC6508's Device status:",
    "Slot  Sub Type             Online    Power      Register       Alarm      Primary",
    "- " * 38 + "-",
    "0     -   AC6508           Present   PowerOn    Registered     Normal     Master",
])

SEC_POLICY = {
    "open": "open",
    "wpa2": "WPA2-PSK",
    "wpa-wpa2": "WPA-WPA2+PSK+AES",
}


def _default_port():
    # AC6508 V200R022C00SPC100 默认物理口为 hybrid、PVID 1（只读采集证据）
    return {"link_type": "hybrid", "pvid": 1, "trunk": [],
            "trunk_all": False, "shutdown": False, "desc": "",
            "isolate": False}


def _port_name(idx):
    """AC6508 面板口：前 10 个 GE，后 2 个 XGE。"""
    if idx < 10:
        return f"GigabitEthernet0/0/{idx + 1}"
    return f"XGigabitEthernet0/0/{idx - 9}"


def _default_vlanif():
    return {"ip": "", "mask": "", "shutdown": False, "dhcp": "",
            "relay": "", "gw_list": [], "option43": ""}


class WlanConfig:
    """一台 AC 的全部配置。"""

    def __init__(self, path: Path):
        self.path = path
        self.sysname = ""
        # 老版本用的三个平铺字段，保留兼容（属性/状态面板还在读）
        self.ssid = DEFAULT_SSID
        self.security = "open"          # open | wpa2 | wpa-wpa2
        self.password = ""
        self.vlan = 0
        self.auth = "no-auth"           # no-auth | mac
        # 只有真的在 AC 上配过 WLAN 才算开通
        self.enabled = False
        # 网络侧
        self.vlans = {1}
        self.ports = {}
        self.port_count = 12
        self.vlanifs = {}
        self.routes = []
        self.dhcp = False
        self.pools = {}                 # name -> {network, mask, gateway, option43, dns}
        self.capwap = ""                # "vlanif 100"
        self.loopback = {"ip": "", "mask": "255.255.255.255"}
        self.ospf = {}                  # {"pid","router_id","areas":{area:[{net,wild}]}}
        # WLAN 模板
        # 真机默认就是 MAC 认证：AP 不在白名单里上不了线
        self.ap_auth = "mac"            # no-auth | mac
        self.aps = {}                   # ap_id -> {mac, name, group}
        self.ap_groups = {}             # name -> {reg, vaps: [{profile, wlan, radio}]}
        self.reg_profiles = {}          # name -> {country}
        self.ssid_profiles = {}         # name -> {ssid}
        self.sec_profiles = {}          # name -> {policy, password}
        self.vap_profiles = {}          # name -> {forward, vlan, ssid_profile, sec_profile}

    # ---------- 存取 ----------
    @classmethod
    def load(cls, path: Path):
        cfg = cls(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return cfg
        cfg.sysname = str(data.get("sysname") or "")
        cfg.ssid = str(data.get("ssid") or DEFAULT_SSID)
        cfg.security = str(data.get("security") or "open")
        if cfg.security not in SEC_POLICY:
            cfg.security = "wpa2" if cfg.security == "wpa2" else "open"
        cfg.password = str(data.get("password") or "")
        try:
            cfg.vlan = int(data.get("vlan") or 0)
        except (TypeError, ValueError):
            cfg.vlan = 0
        cfg.auth = "mac" if data.get("auth") == "mac" else "no-auth"
        cfg.enabled = bool(data.get("enabled", False))
        cfg.vlans = {int(v) for v in (data.get("vlans") or [1])}
        for k, v in (data.get("ports") or {}).items():
            try:
                idx = int(k)
            except ValueError:
                continue
            p = _default_port()
            p["link_type"] = v.get("link_type") if v.get("link_type") in (
                "access", "trunk", "hybrid") else "access"
            p["pvid"] = int(v.get("pvid") or 1)
            p["trunk"] = [int(x) for x in (v.get("trunk") or [1])]
            p["trunk_all"] = bool(v.get("trunk_all"))
            p["shutdown"] = bool(v.get("shutdown"))
            p["desc"] = str(v.get("desc") or "")
            cfg.ports[idx] = p
        for k, v in (data.get("vlanifs") or {}).items():
            try:
                vid = int(k)
            except ValueError:
                continue
            cfg.vlanifs[vid] = {"ip": str(v.get("ip") or ""),
                                "mask": str(v.get("mask") or ""),
                                "shutdown": bool(v.get("shutdown")),
                                "dhcp": str(v.get("dhcp") or "")}
        cfg.routes = [dict(r) for r in (data.get("routes") or [])]
        cfg.dhcp = bool(data.get("dhcp", False))
        cfg.pools = {k: dict(v) for k, v in (data.get("pools") or {}).items()}
        cfg.capwap = str(data.get("capwap") or "")
        lb = data.get("loopback") or {}
        cfg.loopback = {"ip": str(lb.get("ip") or ""),
                        "mask": str(lb.get("mask") or "255.255.255.255")}
        cfg.ospf = data.get("ospf") or {}
        cfg.svc = data.get("svc") or {}
        cfg.ap_auth = "no-auth" if data.get("ap_auth") == "no-auth" else "mac"
        cfg.aps = {str(k): dict(v) for k, v in (data.get("aps") or {}).items()}
        cfg.ap_groups = {}
        for k, v in (data.get("ap_groups") or {}).items():
            grp = dict(v)
            grp["reg"] = str(v.get("reg") or "")
            grp["vaps"] = [dict(x) for x in (v.get("vaps") or [])]
            cfg.ap_groups[k] = grp
        cfg.reg_profiles = {k: dict(v) for k, v in
                            (data.get("reg_profiles") or {}).items()}
        cfg.ssid_profiles = {k: dict(v) for k, v in
                             (data.get("ssid_profiles") or {}).items()}
        cfg.sec_profiles = {k: dict(v) for k, v in
                            (data.get("sec_profiles") or {}).items()}
        cfg.vap_profiles = {k: dict(v) for k, v in
                            (data.get("vap_profiles") or {}).items()}
        return cfg

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "sysname": self.sysname,
            "ssid": self.ssid,
            "security": self.security,
            "password": self.password,
            "vlan": self.vlan,
            "auth": self.auth,
            "enabled": self.enabled,
            "vlans": sorted(self.vlans),
            "ports": {str(k): v for k, v in self.ports.items()},
            "vlanifs": {str(k): v for k, v in self.vlanifs.items()},
            "routes": self.routes,
            "dhcp": self.dhcp,
            "pools": self.pools,
            "capwap": self.capwap,
            "loopback": self.loopback,
            "ospf": self.ospf,
            "ap_auth": self.ap_auth,
            "aps": self.aps,
            "ap_groups": self.ap_groups,
            "reg_profiles": self.reg_profiles,
            "ssid_profiles": self.ssid_profiles,
            "sec_profiles": self.sec_profiles,
            "vap_profiles": self.vap_profiles,
            "svc": getattr(self, "svc", {}),
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(self.path)

    # ---------- 查询 ----------
    def port(self, idx):
        return self.ports.setdefault(idx, _default_port())

    def port_vlans(self, idx):
        """这个 AC 端口在哪些 VLAN 里（和交换机端口同一套语义）。"""
        p = self.port(idx)
        if p["shutdown"]:
            return set()
        if p["link_type"] == "access":
            return {p["pvid"]}
        if p["link_type"] == "trunk":
            return set(self.vlans) if p["trunk_all"] else set(p["trunk"])
        return {p["pvid"]} | set(p.get("trunk") or [])

    def vlanif_ip(self, vid):
        v = self.vlanifs.get(vid) or {}
        return v.get("ip") or ""

    def capwap_ip(self):
        """capwap source interface 的地址。"""
        try:
            _, vid = self.capwap.split()
            return self.vlanif_ip(int(vid.replace("vlanif", "").strip()))
        except Exception:
            return ""

    def pool_for_ip(self, ip):
        """按地址找地址池（AP 拿地址用）。"""
        import ipaddress
        try:
            a = ipaddress.IPv4Address(ip)
        except ValueError:
            return None, None
        for name, p in self.pools.items():
            try:
                net = ipaddress.IPv4Network(f'{p["network"]}/'
                                            f'{p.get("mask") or 24}',
                                            strict=False)
            except ValueError:
                continue
            if a in net:
                return name, p
        return None, None

    def ap_entry(self, mac):
        """按 MAC 找离线导入的 AP。"""
        m = mac.lower().replace("-", "").replace(":", "")
        for apr in self.aps.values():
            if apr.get("mac", "").replace("-", "").replace(":", "").lower() == m:
                return apr
        return None

    def group_vap(self, group):
        """AP 组绑定的第一个 VAP：业务 VLAN / SSID / 安全模板都从这里来。"""
        g = self.ap_groups.get(group or "default") or {}
        for v in (g.get("vaps") or []):
            prof = self.vap_profiles.get(v.get("profile") or "")
            if prof:
                return prof
        return None

    def vap_business_vlan(self, group):
        prof = self.group_vap(group)
        if not prof:
            return 0
        try:
            return int(prof.get("vlan") or 0)
        except (TypeError, ValueError):
            return 0

    def vap_ssid(self, group):
        """VAP 引用的 SSID 模板；没引用就退回默认 SSID（HUAWEI-WLAN）。"""
        prof = self.group_vap(group)
        if not prof:
            return self.ssid or DEFAULT_SSID
        sp = self.ssid_profiles.get(prof.get("ssid_profile") or "") or {}
        return sp.get("ssid") or DEFAULT_SSID

    def vap_security(self, group):
        prof = self.group_vap(group) or {}
        sec = self.sec_profiles.get(prof.get("sec_profile") or "") or {}
        pol = sec.get("policy") or ("open" if not prof else "open")
        return pol, sec.get("password") or ""

    # ---------- 配置文本 ----------
    def text(self):
        lines = ["#", f"sysname {self.sysname or 'AC'}", "#"]
        if self.vlans - {1}:
            lines.append("vlan batch " + " ".join(
                str(v) for v in sorted(self.vlans) if v != 1))
            lines.append("#")
        if self.dhcp:
            lines.append("dhcp enable")
        for name, p in self.pools.items():
            lines.append(f"ip pool {name}")
            lines.append(f' network {p.get("network")} mask {p.get("mask") or 24}')
            if p.get("gateway"):
                lines.append(f' gateway-list {p["gateway"]}')
            if p.get("option43"):
                lines.append(f' option 43 sub-option 3 ascii {p["option43"]}')
            lines.append(" quit")
            lines.append("#")
        for idx in sorted(self.ports):
            p = self.ports[idx]
            if (p["link_type"] == "hybrid" and p["pvid"] == 1
                    and not (p.get("trunk") or p.get("tagged"))
                    and not p["shutdown"] and not p.get("isolate")):
                continue
            lines.append(f"interface {_port_name(idx)}")
            if p["link_type"] == "trunk":
                lines.append(" port link-type trunk")
                if p["pvid"] != 1:
                    lines.append(f" port trunk pvid vlan {p['pvid']}")
                allow = ("all" if p["trunk_all"] else
                         " ".join(str(v) for v in sorted(p["trunk"])))
                lines.append(f" port trunk allow-pass vlan {allow}")
            elif p["link_type"] == "hybrid":
                lines.append(" port link-type hybrid")
                if p["pvid"] != 1:
                    lines.append(f" port hybrid pvid vlan {p['pvid']}")
            else:
                lines.append(" port link-type access")
                if p["pvid"] != 1:
                    lines.append(f" port default vlan {p['pvid']}")
            if p.get("isolate"):
                lines.append(" port-isolate enable")
            lines.append("#")
        for vid in sorted(self.vlanifs):
            v = self.vlanifs[vid]
            if (not v.get("ip") and not v.get("dhcp") and not v.get("relay")
                    and not v.get("gw_list") and not v.get("option43")):
                continue
            lines.append(f"interface Vlanif{vid}")
            if v.get("ip"):
                lines.append(f' ip address {v["ip"]} '
                             f'{v.get("mask") or "255.255.255.0"}')
            if v.get("dhcp"):
                lines.append(f' dhcp select {v["dhcp"]}')
            if v.get("relay"):
                lines.append(f' dhcp relay server-ip {v["relay"]}')
            for g in (v.get("gw_list") or []):
                lines.append(f" dhcp server gateway-list {g}")
            if v.get("option43"):
                lines.append(" dhcp server option 43 sub-option 2 ip-address "
                             + v["option43"])
            lines.append("#")
        for r in self.routes:
            lines.append(f'ip route-static {r["net"]} {r["mask"]} {r["gw"]}')
        if self.loopback.get("ip"):
            lines.append("interface LoopBack0")
            lines.append(f' ip address {self.loopback["ip"]} '
                         f'{self.loopback.get("mask") or "255.255.255.255"}')
            lines.append("#")
        if self.capwap:
            lines.append(f"capwap source interface {self.capwap}")
        for area, nets in (self.ospf.get("areas") or {}).items():
            for n in nets:
                lines.append(f'ospf {self.ospf.get("pid", 1)} area {area} '
                             f'network {n["net"]} {n["wild"]}')
        lines.append("#")
        lines.append("wlan")
        auth_mode = "mac-auth" if self.ap_auth == "mac" else self.ap_auth
        lines.append(f" ap auth-mode {auth_mode}")
        lines.append("#")
        for m, apr in self.aps.items():
            lines.append(f' ap-id {m} ap-mac {apr.get("mac", "")}')
            if apr.get("name"):
                lines.append(f' ap-name {apr["name"]}')
            if apr.get("group"):
                lines.append(f' ap-group {apr["group"]}')
            if apr.get("type"):
                lines.append(f' ap-type {apr["type"]}')
            if apr.get("region"):
                lines.append(f' region-code {apr["region"]}')
            if apr.get("location"):
                lines.append(f' location {apr["location"]}')
            lines.append(" quit")
        for name in self.ap_groups:
            lines.append(f"ap-group name {name}")
            g = self.ap_groups[name]
            if g.get("desc"):
                lines.append(f' description {g["desc"]}')
            if g.get("ap_type"):
                lines.append(f' ap-type {g["ap_type"]}')
            if g.get("reg"):
                lines.append(f' regulatory-domain-profile {g["reg"]}')
            for v in g.get("vaps") or []:
                lines.append(f' vap-profile {v.get("profile")} '
                             f'wlan {v.get("wlan", 1)} '
                             f'radio {v.get("radio", 0)}')
            r = g.get("radio") or {}
            if r:
                lines.append(" radio 0")
                if r.get("channel"):
                    lines.append(f'  channel {r["channel"]}')
                if r.get("power"):
                    lines.append(f'  power {r["power"]}')
                if r.get("bg"):
                    lines.append(f'  802.11bg {r["bg"]}')
                if r.get("a"):
                    lines.append(f'  802.11a {r["a"]}')
            lines.append(" quit")
        for name, p in self.reg_profiles.items():
            lines.append(f"regulatory-domain-profile name {name}")
            lines.append(f' country-code {p.get("country", "CN")}')
            lines.append(" quit")
        for name, p in self.ssid_profiles.items():
            lines.append(f"ssid-profile name {name}")
            lines.append(f' ssid {p.get("ssid", name)}')
            lines.append(" quit")
        for name, p in self.sec_profiles.items():
            lines.append(f"security-profile name {name}")
            lines.append(security_line(p.get("policy") or "open",
                                       p.get("password") or ""))
            lines.append(" quit")
        for name, p in self.vap_profiles.items():
            lines.append(f"vap-profile name {name}")
            lines.append(f' forward-mode {p.get("forward", "direct-forward")}')
            lines.append(f' service-vlan vlan-id {p.get("vlan", 0)}')
            if p.get("sec_profile"):
                lines.append(f' security-profile {p["sec_profile"]}')
            if p.get("ssid_profile"):
                lines.append(f' ssid-profile {p["ssid_profile"]}')
            lines.append(" quit")
        lines.append("#")
        lines.append("return")
        return "\n".join(lines) + "\n"


def security_line(policy, password):
    if policy == "open":
        return " security open"
    if policy == "wpa2":
        return f" security wpa2 psk pass-phrase {password or '******'} aes"
    return f" security wpa-wpa2 psk pass-phrase {password or '******'} aes"


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------

UID = 10



def _handler_errors(fn):
    """显式 handler 的统一异常兜底：维持原命令实现的错误输出格式。"""
    @functools.wraps(fn)
    def wrapper(self, node, tokens):
        try:
            return fn(self, node, tokens)
        except Exception as exc:
            self._p(f"Error: {exc}")
    return wrapper

class AcCLI(TreeMixin, SvcMixin):
    """AC6605 风格的行模式命令行（WLAN 实验够用的那部分）。"""

    TREE_VIEWS = {
        "user": "user",
        "system": "system",
        "wlan": "wlan",
        "ap": "ap",
        "ap-group": "ap-group",
        "ap-group-radio": "radio",
        "ssid-prof": "ssid-prof",
        "vap-prof": "vap-prof",
        "reg-prof": "reg-prof",
        "sec-prof": "security-profile",
        "ip-pool": "ip-pool",
        "iface": "interface",
        "vlanif": "interface",
        "loopback": "interface",
        "vlan": "vlan",
        "ospf": "ospf",
        "ospf-area": "ospf",
    }

    def __init__(self, cfg: WlanConfig, dev_name, ap_rows, sta_rows,
                 on_change=None, history=None, ping_cb=None):
        self.cfg = cfg
        self.ping_cb = ping_cb
        self.dev_name = dev_name
        self.ap_rows = ap_rows or (lambda: [])
        self.sta_rows = sta_rows or (lambda: [])
        self.on_change = on_change
        self.set_view("user")
        self.name = ""            # 当前模板/组/AP/地址池的名字
        self.ap_id = ""
        self.vlan_id = 0
        self.if_idx = 0
        self.out = []
        self.editor = LineEditor(self.prompt, self.execute, self.help,
                                 self.complete, self.out, history)
        self.svc_init()

    # ---------- 输出 ----------
    def prompt(self):
        p = self.svc_prompt()
        if p:
            return p
        state = getattr(self, "view_state", None)
        if state is not None:
            return state.render_prompt()
        return self._render_prompt("user")

    def _render_prompt(self, view: str):
        n = self.cfg.sysname or "AC"
        if view == "user":
            return f"<{n}>"
        if view == "system":
            return f"[{n}]"
        if view == "wlan":
            return f"[{n}-wlan-view]"
        if view == "ap-group":
            return f"[{n}-wlan-ap-group-{getattr(self, 'name', '')}]"
        if view == "ap":
            return f"[{n}-wlan-ap-{getattr(self, 'ap_id', 0)}]"
        if view == "reg-prof":
            return f"[{n}-wlan-regulate-domain-{getattr(self, 'name', '')}]"
        if view == "ssid-prof":
            return f"[{n}-wlan-ssid-prof-{getattr(self, 'name', '')}]"
        if view == "sec-prof":
            return f"[{n}-wlan-sec-prof-{getattr(self, 'name', '')}]"
        if view == "vap-prof":
            return f"[{n}-wlan-vap-prof-{getattr(self, 'name', '')}]"
        if view == "ip-pool":
            return f"[{n}-ip-pool-{getattr(self, 'name', '')}]"
        if view == "iface":
            return (f"[{n}-GigabitEthernet0/0/"
                    f"{getattr(self, 'if_idx', 0) + 1}]")
        if view == "vlanif":
            vid = getattr(self, "vlan_id", 0)
            return f"[{n}-Vlanif{vid}]" if vid else f"[{n}]"
        if view == "vlan":
            vid = getattr(self, "vlan_id", 0)
            return f"[{n}-vlan{vid}]" if vid else f"[{n}]"
        if view == "loopback":
            return f"[{n}-LoopBack0]"
        if view == "ospf":
            return f"[{n}-ospf-{self.cfg.ospf.get('pid', 1)}]"
        if view == "ospf-area":
            return (f"[{n}-ospf-{self.cfg.ospf.get('pid', 1)}"
                    f"-area-{getattr(self, 'area', '0.0.0.0')}]")
        if view == "ap-group-radio":
            return f"[{n}-wlan-ap-group-{getattr(self, 'name', '')}-radio]".replace(
                "-radio", "-radio-0")
        return f"[{n}]"

    def _p(self, text=""):
        self.out.append(text + "\r\n")

    def feed(self, data):
        return self.editor.feed(data)

    def _match(self, cmd, names):
        """只做精确匹配；缩写已经由命令树的 canonical_tokens 还原。"""
        return cmd if cmd in names else None

    def _execute_pipe_filter(self, line):
        """支持 VRP 的 `display ... | include/exclude/begin <text>` 过滤。"""
        if "|" not in line:
            return False
        base, _, filt = line.partition("|")
        base = base.strip()
        if not base or not base.lower().startswith(("display", "disp", "dis")):
            return False
        import re
        m = re.match(r"^\s*(include|exclude|begin)\s+(.+?)\s*$", filt,
                     re.IGNORECASE)
        if not m:
            return False
        op, pat = m.group(1).lower(), m.group(2).strip()
        mark = len(self.out)
        self.execute(base)
        lines = "".join(self.out[mark:]).splitlines()
        del self.out[mark:]
        if op == "include":
            kept = [ln for ln in lines if pat.lower() in ln.lower()]
        elif op == "exclude":
            kept = [ln for ln in lines if pat.lower() not in ln.lower()]
        else:
            idx = next((i for i, ln in enumerate(lines)
                        if pat.lower() in ln.lower()), None)
            kept = lines[idx:] if idx is not None else []
        for ln in kept:
            self._p(ln)
        return True

    def execute(self, line):
        line = line.strip()
        if not line:
            return
        if self._execute_pipe_filter(line):
            return
        if self.add_auth_denied(line):
            return
        toks = line.split()
        cmd = toks[0].lower()
        if self.svc_execute(cmd, toks, line):
            self._svc_save()
            return
        # Profile 禁用的能力：帮助与执行统一拒绝，不得回退旧分发器（M6）。
        if self.add_profile_denied(line):
            return
        if self.view in ("iface", "vlanif", "loopback") and \
                "interface".startswith(cmd):
            self.set_view("system")
        # M8：执行统一走命令树 + handler 注册表；未解析命令不再回退旧分发器
        if self.tree_primary(line):
            return
        # 两条规范树外的历史命令仍按原 CLI 行为兼容处理（不经过旧分发入口）
        if self.view == "ospf" and len(toks) > 1 and \
                "router-id".startswith(cmd):
            self.cmd_router_id(None, toks)
            return
        if self.view == "sec-prof" and len(toks) > 1 and \
                "security".startswith(cmd):
            self.cmd_security(None, toks)
            return
        self._p("Error: Unrecognized command found at '^' position.")

    # ---------- 命令树 handler：逐条命令显式实现 ----------
    TREE_ALIASES = {
        "system-view": "cmd_system_view",
        "router-id": "cmd_router_id",
        "ap-group": "cmd_ap_group",
        "ap-id": "cmd_ap_id",
        "regulatory-domain-profile": "cmd_regulatory_domain_profile",
        "ssid-profile": "cmd_ssid_profile",
        "security-profile": "cmd_security_profile",
        "vap-profile": "cmd_vap_profile",
        "ap-name": "cmd_ap_name",
        "ap-type": "cmd_ap_type",
        "region-code": "cmd_region_code",
        "802.11bg": "cmd_802_11bg",
        "802.11a": "cmd_802_11a",
        "cali": "cmd_calibrate",
        "country-code": "cmd_country_code",
        "forward-mode": "cmd_forward_mode",
        "service-vlan": "cmd_service_vlan",
        "gateway-list": "cmd_gateway_list",
        "dns-list": "cmd_dns_list",
    }

    _HANDLED_VIEWS = (
        "user", "system", "wlan", "ap-group", "ap", "reg-prof",
        "ssid-prof", "sec-prof", "vap-prof", "ip-pool", "iface", "vlanif",
        "loopback", "ospf", "ospf-area", "ap-group-radio",
    )

    def _wlan_vlan_view_guard(self):
        """VLAN 视图下旧行为：任意命令先回系统视图且不执行该命令。"""
        if self.view == "vlan":
            self.set_view("system")
            return True
        return False

    def _ensure_view_state(self):
        """保持原各视图实现入口的对象默认值，不承担命令分派。"""
        view = self.view
        cfg = self.cfg
        if view in ("ap-group", "ap-group-radio"):
            cfg.ap_groups.setdefault(self.name, {"reg": "", "vaps": []})
        elif view == "ap":
            cfg.aps.setdefault(self.ap_id, {"mac": "", "name": "",
                                            "group": "default"})
        elif view == "reg-prof":
            cfg.reg_profiles.setdefault(self.name, {"country": "CN"})
        elif view == "ssid-prof":
            cfg.ssid_profiles.setdefault(self.name, {"ssid": self.name})
        elif view == "sec-prof":
            cfg.sec_profiles.setdefault(self.name, {"policy": "open",
                                                    "password": ""})
        elif view == "vap-prof":
            cfg.vap_profiles.setdefault(
                self.name, {"forward": "direct-forward", "vlan": 0,
                            "ssid_profile": "", "sec_profile": ""})
        elif view == "ip-pool":
            cfg.pools.setdefault(self.name, {})
        elif view == "iface":
            cfg.port(self.if_idx)
        elif view == "vlanif":
            cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())

    @_handler_errors
    def cmd_system_view(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "user":
            self.set_view("system")
            self._p("Enter system view, return user view with Ctrl+Z.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_display(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        view = self.view
        cfg = self.cfg
        if view in ("user", "system", "wlan"):
            self._display(tokens[1:])
        elif view == "ap-group":
            g = cfg.ap_groups[self.name]
            self._p(f"ap-group name {self.name}")
            if g.get("desc"):
                self._p(f' description {g["desc"]}')
            if g.get("ap_type"):
                self._p(f' ap-type {g["ap_type"]}')
            if g.get("reg"):
                self._p(f' regulatory-domain-profile {g["reg"]}')
            for v in g.get("vaps") or []:
                self._p(f' vap-profile {v["profile"]} wlan {v["wlan"]} '
                        f'radio {v["radio"]}')
            self._p("#")
        elif view == "ap":
            apr = cfg.aps[self.ap_id]
            self._p(f'ap-id {self.ap_id} ap-mac {apr.get("mac", "")}')
            if apr.get("name"):
                self._p(f' ap-name {apr["name"]}')
            if apr.get("group"):
                self._p(f' ap-group {apr["group"]}')
            if apr.get("type"):
                self._p(f' ap-type {apr["type"]}')
            if apr.get("region"):
                self._p(f' region-code {apr["region"]}')
            if apr.get("location"):
                self._p(f' location {apr["location"]}')
            self._p("#")
        elif view == "reg-prof":
            p = cfg.reg_profiles[self.name]
            self._p(f"country-code {p.get('country', 'CN')}")
        elif view == "ssid-prof":
            p = cfg.ssid_profiles[self.name]
            self._p(f'ssid {p.get("ssid", "")}')
        elif view == "sec-prof":
            p = cfg.sec_profiles[self.name]
            self._p(security_line(p.get("policy") or "open",
                                  p.get("password") or "").strip())
        elif view == "vap-prof":
            p = cfg.vap_profiles[self.name]
            self._p(f'forward-mode {p.get("forward")}')
            self._p(f'service-vlan vlan-id {p.get("vlan")}')
            if p.get("sec_profile"):
                self._p(f'security-profile {p["sec_profile"]}')
            if p.get("ssid_profile"):
                self._p(f'ssid-profile {p["ssid_profile"]}')
        elif view == "ip-pool":
            p = cfg.pools[self.name]
            self._p(f'ip pool {self.name}')
            self._p(f' network {p.get("network")} mask {p.get("mask")}')
            if p.get("gateway"):
                self._p(f' gateway-list {p["gateway"]}')
            if p.get("dns"):
                self._p(' dns-list ' + ' '.join(p["dns"]))
            if p.get("option43"):
                self._p(' option 43 sub-option 3 ascii ' + p["option43"])
            self._p(" quit")
        elif view == "iface":
            p = cfg.port(self.if_idx)
            self._p(f"interface {_port_name(self.if_idx)}")
            self._p(f' port link-type {p["link_type"]}')
            if p["link_type"] == "trunk":
                allow = ("all" if p["trunk_all"] else
                         " ".join(str(v) for v in sorted(p["trunk"])))
                self._p(f" port trunk allow-pass vlan {allow}")
            elif p["pvid"] != 1:
                self._p(f' port default vlan {p["pvid"]}')
            if p.get("isolate"):
                self._p(" port-isolate enable")
            self._p("#")
        elif view == "vlanif":
            v = cfg.vlanifs[self.vlan_id]
            self._p(f"interface Vlanif{self.vlan_id}")
            if v.get("ip"):
                self._p(f' ip address {v["ip"]} {v.get("mask")}')
            if v.get("dhcp"):
                self._p(f'dhcp select {v["dhcp"]}')
            if v.get("relay"):
                self._p(f' dhcp relay server-ip {v["relay"]}')
            for g in (v.get("gw_list") or []):
                self._p(f" dhcp server gateway-list {g}")
            if v.get("option43"):
                self._p(" dhcp server option 43 sub-option 2 ip-address "
                        + v["option43"])
            self._p("#")
        elif view == "loopback":
            p = cfg.loopback
            self._p("interface LoopBack0")
            if p.get("ip"):
                self._p(f' ip address {p["ip"]} {p.get("mask")}')
            self._p("#")
        elif view == "ospf":
            ospf = cfg.ospf or {"pid": 1, "areas": {}}
            self._p(f'ospf {ospf.get("pid", 1)} router-id '
                    f'{ospf.get("router_id", "")}')
            for area, nets in (ospf.get("areas") or {}).items():
                self._p(f" area {area}")
                for n in nets:
                    self._p(f'  network {n["net"]} {n["wild"]}')
        elif view == "ospf-area":
            ospf = cfg.ospf or {"pid": 1, "areas": {}}
            for n in (ospf.get("areas", {}).get(
                    getattr(self, "area", "0.0.0.0"), []) or []):
                self._p(f' network {n["net"]} {n["wild"]}')
        elif view == "ap-group-radio":
            g = cfg.ap_groups[self.name]
            r = g.get("radio") or {}
            if r.get("channel"):
                self._p(f' channel {r["channel"]}')
            if r.get("power"):
                self._p(f' power {r["power"]}')
            if r.get("bg"):
                self._p(f' 802.11bg {r["bg"]}')
            if r.get("a"):
                self._p(f' 802.11a {r["a"]}')
            for v in g.get("vaps") or []:
                if v.get("radio") == 0:
                    self._p(f' vap-profile {v["profile"]} wlan {v["wlan"]}')
            if g.get("calibrate"):
                self._p(f' calibrate {g["calibrate"]}')

    def cmd_display_version(self):
        return AC6508_VERSION_OUTPUT

    def cmd_display_device(self):
        return AC6508_DEVICE_OUTPUT

    def cmd_display_interface_brief(self):
        """display interface brief：对齐 AC6508 真机回显（未配置默认态）。"""
        lines = [
            "PHY: Physical",
            "*down: administratively down",
            "(l): loopback",
            "(s): spoofing",
            "(b): BFD down",
            "(e): ETHOAM down",
            "InUti/OutUti: input utility/output utility",
            "Interface                   PHY   Protocol  InUti OutUti   inErrors  outErrors",
            "Ethernet0/0/47              up    up           0%     0%          0          0",
        ]
        for idx in range(1, 11):
            lines.append(
                f"{'GigabitEthernet0/0/' + str(idx):<28}down  down         "
                "0%     0%          0          0")
        lines.append(
            f"{'NULL0':<28}up    up(s)        0%     0%          0          0")
        vid_set = set(self.cfg.vlanifs) | {1}
        for vid in sorted(vid_set):
            v = self.cfg.vlanifs.get(vid) or {}
            if v.get("ip"):
                lines.append(
                    f"{'Vlanif' + str(vid):<28}up    up         "
                    "--     --          0          0")
            else:
                lines.append(
                    f"{'Vlanif' + str(vid):<28}down  down         "
                    "--     --          0          0")
        for idx in (1, 2):
            lines.append(
                f"{'XGigabitEthernet0/0/' + str(idx):<28}down  down         "
                "0%     0%          0          0")
        return "\n".join(lines)

    def cmd_display_capwap_configuration(self, node=None, tokens=None):
        """display capwap configuration：按 AC6508 真机只读采集的字段输出。

        默认值与真机未配置状态一致；配置 capwap source interface vlanif N 后，
        Source interface IPv4 显示 VlanifN。
        """
        src = "-"
        capwap = str(getattr(self.cfg, "capwap", "") or "").strip()
        parts = capwap.split()
        if len(parts) == 2 and parts[0].lower() == "vlanif":
            src = f"Vlanif{parts[1]}"
        lines = [
            "  ---------------------------------------------------------------",
            f"  {'Source interface IPv4':<49}: {src}",
            "  Source interface IPv6                            : -",
            "  Source IPv4 address                              : -",
            "  Source IPv6 address                              : -",
            "  Echo interval(seconds)                           : 25",
            "  Echo times                                       : 6",
            "  Control priority(server to client)               : 7",
            "  Control priority(client to server)               : 7",
            "  Data-link DTLS encrypt                           : disable",
            "  Data-link inter-controller DTLS encrypt          : disable",
            "  Control-link DTLS encrypt                        : auto",
            "  DTLS PSK value                                   : ******",
            "  Control-link inter-controller DTLS encrypt       : auto",
            "  Inter-controller DTLS PSK value                  : ******",
            "  IP version                                       : IPv4",
            "  Message-integrity PSK value                      : ******",
            "  Message-integrity check switch                   : enable",
            "  Sensitive-info PSK value                         : ******",
            "  Sensitive-info inter-controller PSK value        : ******",
            "  DTLS no-auth status                              : disable",
            "  DTLS cert-mandatory-match status                 : enable",
            "  DTLS version1.0 status                           : disable",
            "  DTLS cbc status                                  : disable",
            "  ---------------------------------------------------------------",
        ]
        return "\n".join(lines)

    def cmd_display_this(self, node, tokens):
        self._display(["this"])

    def cmd_display_current_configuration(self, node, tokens):
        self._display(["current-configuration"])

    @_handler_errors
    def cmd_save(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view in ("user", "system", "wlan"):
            self.cfg.save()
            self._p("The current configuration is saved successfully.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    def cmd_quit(self, node, tokens):
        if self.view == "user":
            self._p("  Configuration console exit.")
        else:
            self.quit_view()

    @_handler_errors
    def cmd_ping(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "user":
            ip = tokens[1] if len(tokens) > 1 else ""
            if not ip:
                self._p("Error: Incomplete command found at '^' position.")
            elif self.ping_cb is None:
                self._p("  PING not supported on this AC.")
            else:
                for ln in self.ping_cb(ip):
                    self._p(ln)
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_sysname(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "system" and len(tokens) > 1:
            self.cfg.sysname = tokens[1][:32]
            self._changed()
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_vlan(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "system":
            if len(tokens) > 1 and tokens[1].lower() == "batch":
                for t in tokens[2:]:
                    for v in _parse_vlan_list(t):
                        self.cfg.vlans.add(v)
                self._changed()
            elif len(tokens) > 1:
                try:
                    vid = int(tokens[1])
                except ValueError:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                self.cfg.vlans.add(vid)
                self.vlan_id = vid
                self.set_view("vlan")
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_interface(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        if self.view in ("iface", "vlanif", "loopback"):
            self.set_view("system")
        self._ensure_view_state()
        if self.view == "system":
            if len(tokens) > 1 and \
                    tokens[1].lower().startswith("loopback"):
                self.set_view("loopback")
            elif len(tokens) > 1:
                what = tokens[1]
                if len(tokens) > 2 and "/" not in what \
                        and not what[-1:].isdigit():
                    what += tokens[2]
                self._interface(what)
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ip(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        view = self.view
        cfg = self.cfg
        if view == "system":
            if len(tokens) > 2 and tokens[1].lower() == "pool":
                self._pool_entry(tokens[2])
            elif len(tokens) > 2 and \
                    tokens[1].lower().startswith("route"):
                if len(tokens) < 5:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                net, mask = tokens[2], tokens[3]
                if mask.isdigit():
                    mask = str(__import__("ipaddress").IPv4Network(
                        f"0.0.0.0/{mask}").netmask)
                cfg.routes = [r for r in cfg.routes
                              if not (r["net"] == net and r["mask"] == mask)]
                cfg.routes.append({"net": net, "mask": mask, "gw": tokens[4]})
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif view == "vlanif":
            v = cfg.vlanifs[self.vlan_id]
            if len(tokens) >= 4:
                v["ip"] = tokens[2]
                mask = tokens[3]
                if mask.isdigit():
                    mask = str(__import__("ipaddress").IPv4Network(
                        f"0.0.0.0/{mask}").netmask)
                v["mask"] = mask
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif view == "loopback":
            if len(tokens) >= 4:
                lb = cfg.loopback
                lb["ip"] = tokens[2]
                mask = tokens[3]
                if mask.isdigit():
                    mask = str(__import__("ipaddress").IPv4Network(
                        f"0.0.0.0/{mask}").netmask)
                lb["mask"] = mask
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_dhcp(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        view = self.view
        cfg = self.cfg
        if view == "system":
            if len(tokens) > 1 and tokens[1].lower() == "enable":
                cfg.dhcp = True
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif view == "vlanif":
            v = cfg.vlanifs[self.vlan_id]
            if len(tokens) > 2 and tokens[1].lower() == "select":
                mode = self._match(tokens[2].lower(),
                                   ("interface", "relay", "global"))
                if not mode:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                v["dhcp"] = mode
                cfg.dhcp = True
                self._changed()
            elif len(tokens) > 3 and tokens[1].lower() == "relay" \
                    and tokens[2].lower() == "server-ip":
                v["relay"] = tokens[3]
                self._changed()
            elif len(tokens) > 3 and tokens[1].lower() == "server" \
                    and tokens[2].lower() == "gateway-list":
                v["gw_list"] = list(tokens[3:])
                self._changed()
            elif len(tokens) > 3 and tokens[1].lower() == "server" \
                    and tokens[2].lower() == "option":
                v["option43"] = tokens[-1]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_capwap(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        low = [t.lower() for t in tokens]
        if self.view == "system" and len(low) >= 4 and \
                low[:4] == ["capwap", "source", "interface", "vlanif"]:
            if len(tokens) != 5:
                self._p("Error: Incomplete command found at '^' position.")
                return
            if not tokens[4].isdigit() or not 1 <= int(tokens[4]) <= 4094:
                self._p("Error: Wrong parameter found at '^' position.")
                return
            self.cfg.capwap = f"vlanif {tokens[4]}"
            self._changed()
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_wlan(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "system":
            self.set_view("wlan")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_undo(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        view = self.view
        cfg = self.cfg
        if view == "system":
            if len(tokens) > 1:
                if tokens[1].lower() == "dhcp":
                    cfg.dhcp = False
                    for v in cfg.vlanifs.values():
                        v["dhcp"] = ""
                    self._changed()
                elif tokens[1].lower() == "vlan" and len(tokens) > 2:
                    for t in tokens[2:]:
                        for vid in _parse_vlan_list(t):
                            if vid != 1:
                                cfg.vlans.discard(vid)
                    self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif view == "iface":
            p = cfg.port(self.if_idx)
            sub = tokens[1].lower() if len(tokens) > 1 else ""
            if sub == "shutdown":
                p["shutdown"] = False
            elif sub.startswith("port-isolate"):
                p["isolate"] = False
            elif sub.startswith("port"):
                p.update(_default_port())
            self._changed()
        elif view == "vlanif":
            v = cfg.vlanifs[self.vlan_id]
            what = (self._match(tokens[2].lower(),
                                ("select", "relay", "server"))
                    if len(tokens) > 2 else None)
            if what == "select":
                v["dhcp"] = ""
            elif what == "relay":
                v["relay"] = ""
            elif what == "server":
                v["gw_list"] = []
                v["option43"] = ""
            else:
                v["dhcp"], v["relay"] = "", ""
                v["gw_list"], v["option43"] = [], ""
            self._changed()
        elif view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ospf(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "system":
            try:
                pid = int(tokens[1]) if len(tokens) > 1 and \
                    tokens[1].isdigit() else 1
            except (IndexError, ValueError):
                pid = 1
            ospf = dict(self.cfg.ospf or {})
            ospf["pid"] = pid
            low = [t.lower() for t in tokens]
            if "router-id" in low:
                idx = low.index("router-id")
                if idx + 1 < len(tokens):
                    ospf["router_id"] = tokens[idx + 1]
            ospf.setdefault("areas", {})
            self.cfg.ospf = ospf
            self.set_view("ospf")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    def cmd_return(self, node, tokens):
        self.set_view("user")

    @_handler_errors
    def cmd_area(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ospf":
            ospf = self.cfg.ospf or {"pid": 1, "areas": {}}
            self.area = tokens[1] if len(tokens) > 1 else "0.0.0.0"
            if self.area == "0":
                self.area = "0.0.0.0"
            ospf.setdefault("areas", {}).setdefault(self.area, [])
            self.cfg.ospf = ospf
            self.set_view("ospf-area")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_network(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ospf":
            self._p("Error: Unrecognized command found at '^' position.")
        elif self.view == "ospf-area":
            if len(tokens) >= 3:
                ospf = self.cfg.ospf or {"pid": 1, "areas": {}}
                area = getattr(self, "area", "0.0.0.0")
                if area == "0":
                    area = "0.0.0.0"
                ospf.setdefault("areas", {}).setdefault(area, []).append(
                    {"net": tokens[1], "wild": tokens[2]})
                self.cfg.ospf = ospf
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view == "ip-pool":
            if len(tokens) >= 3:
                p = self.cfg.pools.setdefault(self.name, {})
                p["network"] = tokens[1]
                p["mask"] = tokens[2]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_router_id(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ospf":
            if len(tokens) > 1:
                ospf = self.cfg.ospf or {"pid": 1, "areas": {}}
                ospf["router_id"] = tokens[1]
                self.cfg.ospf = ospf
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ap(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "wlan" and len(tokens) >= 2 and \
                tokens[1].lower() == "auth-mode":
            if len(tokens) != 3:
                self._p("Error: Incomplete command found at '^' position.")
                return
            choice = tokens[2].lower()
            if choice.startswith("mac"):
                self.cfg.ap_auth = "mac"
            elif choice.startswith("no-auth"):
                self.cfg.ap_auth = "no-auth"
            elif choice.startswith("sn-auth"):
                self._p("Error: NOT_IMPLEMENTED: ap auth-mode sn-auth is "
                        "recognized but not implemented in this clone.")
                return
            else:
                self._p("Error: Unrecognized command found at '^' position.")
                return
            self._changed()
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ap_group(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        cfg = self.cfg
        if self.view == "wlan":
            if len(tokens) > 2:
                gname = tokens[2]
                cfg.ap_groups.setdefault(gname, {"reg": "", "vaps": []})
                self.name = gname
                self.set_view("ap-group")
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view == "ap":
            if len(tokens) > 1:
                apr = cfg.aps.setdefault(self.ap_id, {"mac": "", "name": "",
                                                      "group": "default"})
                apr["group"] = tokens[1]
                cfg.ap_groups.setdefault(tokens[1], {"reg": "", "vaps": []})
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ap_id(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "wlan":
            if len(tokens) >= 4:
                aid = tokens[1]
                mac = tokens[3].replace(".", "-")
                self.cfg.aps.setdefault(aid, {"mac": mac, "name": "",
                                              "group": "default"})
                self.cfg.aps[aid]["mac"] = mac
                self.ap_id = aid
                self.set_view("ap")
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_regulatory_domain_profile(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "wlan":
            if len(tokens) > 2:
                pname = tokens[2]
                self.cfg.reg_profiles.setdefault(pname, {"country": "CN"})
                self.name = pname
                self.set_view("reg-prof")
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view == "ap-group":
            if len(tokens) > 1:
                g = self.cfg.ap_groups.setdefault(self.name,
                                                 {"reg": "", "vaps": []})
                g["reg"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ssid_profile(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        cfg = self.cfg
        if self.view == "wlan":
            if len(tokens) > 2:
                pname = tokens[2]
                cfg.ssid_profiles.setdefault(pname, {"ssid": pname})
                self.name = pname
                self.set_view("ssid-prof")
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view == "vap-prof":
            if len(tokens) > 1:
                p = cfg.vap_profiles.setdefault(
                    self.name, {"forward": "direct-forward", "vlan": 0,
                                "ssid_profile": "", "sec_profile": ""})
                p["ssid_profile"] = tokens[1]
                cfg.ssid_profiles.setdefault(tokens[1], {"ssid": tokens[1]})
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_security_profile(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        cfg = self.cfg
        if self.view == "wlan":
            if len(tokens) > 2:
                pname = tokens[2]
                cfg.sec_profiles.setdefault(pname, {"policy": "open",
                                                    "password": ""})
                self.name = pname
                self.set_view("sec-prof")
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view == "vap-prof":
            if len(tokens) > 1:
                p = cfg.vap_profiles.setdefault(
                    self.name, {"forward": "direct-forward", "vlan": 0,
                                "ssid_profile": "", "sec_profile": ""})
                p["sec_profile"] = tokens[1]
                cfg.sec_profiles.setdefault(tokens[1], {"policy": "open",
                                                        "password": ""})
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_vap_profile(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        cfg = self.cfg
        if self.view == "wlan":
            if len(tokens) > 2:
                pname = tokens[2]
                cfg.vap_profiles.setdefault(
                    pname, {"forward": "direct-forward", "vlan": 0,
                            "ssid_profile": "", "sec_profile": ""})
                self.name = pname
                self.set_view("vap-prof")
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view == "ap-group":
            if len(tokens) >= 3:
                g = cfg.ap_groups.setdefault(self.name,
                                             {"reg": "", "vaps": []})
                prof = tokens[1]
                wlan = 1
                radio = 0
                for i, t in enumerate(tokens):
                    if t.lower() == "wlan" and i + 1 < len(tokens):
                        try:
                            wlan = int(tokens[i + 1])
                        except ValueError:
                            pass
                    if t.lower() == "radio" and i + 1 < len(tokens):
                        try:
                            radio = int(tokens[i + 1])
                        except ValueError:
                            pass
                g["vaps"] = [v for v in g["vaps"]
                             if not (v.get("wlan") == wlan
                                     and v.get("radio") == radio)]
                g["vaps"].append({"profile": prof, "wlan": wlan,
                                  "radio": radio})
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view == "ap-group-radio":
            if len(tokens) > 1:
                g = cfg.ap_groups.setdefault(self.name,
                                             {"reg": "", "vaps": []})
                prof = tokens[1]
                wlan = 1
                for i, t in enumerate(tokens):
                    if t.lower() == "wlan" and i + 1 < len(tokens):
                        try:
                            wlan = int(tokens[i + 1])
                        except ValueError:
                            pass
                g["vaps"] = [v for v in g.get("vaps", [])
                             if not (v.get("wlan") == wlan
                                     and v.get("radio") == 0)]
                g["vaps"].append({"profile": prof, "wlan": wlan, "radio": 0})
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ap_name(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap":
            if len(tokens) > 1:
                apr = self.cfg.aps.setdefault(
                    self.ap_id, {"mac": "", "name": "", "group": "default"})
                apr["name"] = tokens[1][:32]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ap_type(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap":
            if len(tokens) > 1:
                apr = self.cfg.aps.setdefault(
                    self.ap_id, {"mac": "", "name": "", "group": "default"})
                apr["type"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Incomplete command found at '^' position.")
        elif self.view == "ap-group":
            if len(tokens) > 1:
                g = self.cfg.ap_groups.setdefault(
                    self.name, {"reg": "", "vaps": []})
                g["ap_type"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Incomplete command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_region_code(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap":
            if len(tokens) > 1:
                apr = self.cfg.aps.setdefault(
                    self.ap_id, {"mac": "", "name": "", "group": "default"})
                apr["region"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Incomplete command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_location(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap":
            if len(tokens) > 1:
                apr = self.cfg.aps.setdefault(
                    self.ap_id, {"mac": "", "name": "", "group": "default"})
                apr["location"] = " ".join(tokens[1:])
                self._changed()
            else:
                self._p("Error: Incomplete command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_channel(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap-group-radio":
            if len(tokens) > 1:
                g = self.cfg.ap_groups.setdefault(
                    self.name, {"reg": "", "vaps": []})
                r = g.setdefault("radio", {})
                r["channel"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Incomplete command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_power(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap-group-radio":
            if len(tokens) > 1:
                g = self.cfg.ap_groups.setdefault(
                    self.name, {"reg": "", "vaps": []})
                r = g.setdefault("radio", {})
                r["power"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Incomplete command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_802_11bg(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap-group-radio":
            if len(tokens) > 1:
                g = self.cfg.ap_groups.setdefault(
                    self.name, {"reg": "", "vaps": []})
                g.setdefault("radio", {})["bg"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Incomplete command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_802_11a(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap-group-radio":
            if len(tokens) > 1:
                g = self.cfg.ap_groups.setdefault(
                    self.name, {"reg": "", "vaps": []})
                g.setdefault("radio", {})["a"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Incomplete command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_country_code(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "reg-prof":
            if len(tokens) > 1:
                p = self.cfg.reg_profiles.setdefault(self.name,
                                                     {"country": "CN"})
                p["country"] = tokens[1].upper()
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ssid(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ssid-prof":
            p = self.cfg.ssid_profiles.setdefault(self.name,
                                                  {"ssid": self.name})
            if len(tokens) > 1:
                p["ssid"] = tokens[1][:32]
                self.cfg.ssid = p["ssid"]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_security(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "sec-prof":
            p = self.cfg.sec_profiles.setdefault(
                self.name, {"policy": "open", "password": ""})
            if len(tokens) > 1:
                pol = tokens[1].lower()
                if pol == "open":
                    p["policy"], p["password"] = "open", ""
                elif pol in ("wpa2", "wpa-wpa2", "wpa", "wpa2-psk"):
                    if len(tokens) >= 5 and \
                            tokens[2].lower().startswith("psk"):
                        p["policy"] = ("wpa-wpa2" if "wpa-wpa2" in pol
                                       else "wpa2")
                        p["password"] = tokens[4][:63]
                    else:
                        self._p("Error: Incomplete command found at '^' position.")
                        return
                else:
                    self._p("Error: Unrecognized command found at '^' position.")
                    return
                self.cfg.security = p["policy"]
                self.cfg.password = p["password"]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_forward_mode(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "vap-prof":
            p = self.cfg.vap_profiles.setdefault(
                self.name, {"forward": "direct-forward", "vlan": 0,
                            "ssid_profile": "", "sec_profile": ""})
            if len(tokens) > 1:
                p["forward"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_service_vlan(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "vap-prof":
            p = self.cfg.vap_profiles.setdefault(
                self.name, {"forward": "direct-forward", "vlan": 0,
                            "ssid_profile": "", "sec_profile": ""})
            if len(tokens) > 1:
                try:
                    p["vlan"] = int(tokens[-1])
                except ValueError:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                self.cfg.vlans.add(p["vlan"])
                self.cfg.vlan = p["vlan"]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_calibrate(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap-group-radio":
            g = self.cfg.ap_groups.setdefault(self.name,
                                              {"reg": "", "vaps": []})
            g["calibrate"] = " ".join(tokens[1:])
            self._changed()
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_cali(self, node, tokens):
        # 方法名对应命令树关键字 cali；实际实现沿用 cmd_calibrate。
        return self.cmd_calibrate(node, tokens)

    @_handler_errors
    def cmd_gateway_list(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ip-pool":
            p = self.cfg.pools.setdefault(self.name, {})
            if len(tokens) > 1:
                p["gateway"] = tokens[1]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_option(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ip-pool":
            p = self.cfg.pools.setdefault(self.name, {})
            text = " ".join(tokens[1:])
            if "ascii" in text:
                p["option43"] = text.split("ascii", 1)[1].strip()
            self._changed()
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_dns_list(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ip-pool":
            p = self.cfg.pools.setdefault(self.name, {})
            if len(tokens) > 1:
                p["dns"] = tokens[1:]
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_port(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "iface":
            p = self.cfg.port(self.if_idx)
            if len(tokens) > 1:
                sub = self._match(tokens[1].lower(),
                                  ("link-type", "trunk", "default", "hybrid"))
                if sub == "link-type" and len(tokens) > 2:
                    lt = self._match(tokens[2].lower(), ("access", "trunk"))
                    if lt:
                        p["link_type"] = lt
                        self._changed()
                    else:
                        self._p("Error: Unrecognized command found at '^' position.")
                elif sub == "trunk":
                    self._port_trunk(p, tokens)
                elif sub == "default" and len(tokens) > 3:
                    try:
                        p["pvid"] = int(tokens[-1])
                        self.cfg.vlans.add(p["pvid"])
                    except ValueError:
                        self._p("Error: Incomplete command found at '^' position.")
                        return
                    self._changed()
                else:
                    self._p("Error: Unrecognized command found at '^' position.")
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_description(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "iface":
            p = self.cfg.port(self.if_idx)
            p["desc"] = " ".join(tokens[1:])
            self._changed()
        elif self.view == "ap-group":
            g = self.cfg.ap_groups.setdefault(
                self.name, {"reg": "", "vaps": []})
            g["desc"] = " ".join(tokens[1:])
            self._changed()
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_radio(self, node, tokens):
        if self._wlan_vlan_view_guard():
            return
        self._ensure_view_state()
        if self.view == "ap-group":
            self.set_view("ap-group-radio")
        elif self.view in self._HANDLED_VIEWS:
            self._p("Error: Unrecognized command found at '^' position.")

    def _interface(self, what):
        low = what.lower()
        if low.startswith("vlanif"):
            try:
                vid = int(low[6:])
            except ValueError:
                self._p("Error: Incomplete command found at '^' position.")
                return
            self.cfg.vlanifs.setdefault(vid, _default_vlanif())
            self.vlan_id = vid
            self.set_view("vlanif")
            return
        if low.startswith("xgigabitethernet") or low.startswith("xge"):
            tail = what.split("/")[-1]
            try:
                idx = int(tail) + 9
            except ValueError:
                self._p("Error: Incomplete command found at '^' position.")
                return
            if not 10 <= idx < self.cfg.port_count:
                self._p("Error: Wrong parameter found at '^' position.")
                return
            self.cfg.port(idx)
            self.if_idx = idx
            self.set_view("iface")
            return
        if low.startswith("gigabitethernet") or low.startswith("ge"):
            tail = what.split("/")[-1]
            try:
                # 接口名是 1 起（GE0/0/1 = 端口 0）
                idx = int(tail) - 1
            except ValueError:
                self._p("Error: Incomplete command found at '^' position.")
                return
            if not 0 <= idx < min(10, self.cfg.port_count):
                self._p("Error: Wrong parameter found at '^' position.")
                return
            self.cfg.port(idx)
            self.if_idx = idx
            self.set_view("iface")
            return
        self._p("Error: Unrecognized command found at '^' position.")

    def _pool_entry(self, name):
        """ip pool 是系统视图下的子视图，从这里进去。"""
        self.cfg.pools.setdefault(name, {"network": "", "mask": 24,
                                         "gateway": "", "option43": "",
                                         "dns": []})
        self.name = name
        self.set_view("ip-pool")

    # ---------- 接口 ----------
    def _port_trunk(self, p, toks):
        sub = toks[2].lower() if len(toks) > 2 else ""
        if sub == "allow-pass":
            if len(toks) > 3 and toks[3].lower() == "vlan":
                vals = toks[4:]
            else:
                vals = toks[3:]
            if any(v.lower() == "all" for v in vals):
                p["trunk_all"] = True
                p["trunk"] = sorted(self.cfg.vlans)
            else:
                p["trunk_all"] = False
                p["trunk"] = sorted({v for t in vals
                                     for v in _parse_vlan_list(t)})
                self.cfg.vlans |= set(p["trunk"])
            self._changed()
        elif sub == "pvid" and len(toks) > 4:
            try:
                p["pvid"] = int(toks[4])
                self.cfg.vlans.add(p["pvid"])
            except ValueError:
                self._p("Error: Incomplete command found at '^' position.")
                return
            self._changed()
        else:
            self._p("Error: Unrecognized command found at '^' position.")

    # ---------- 显示 ----------
    @staticmethod
    def _vlan_ranges(vlans):
        vs = sorted(set(int(v) for v in vlans))
        if not vs:
            return "-"
        out, start, prev = [], vs[0], vs[0]
        for v in vs[1:]:
            if v == prev + 1:
                prev = v
                continue
            out.append(str(start) if start == prev else f"{start}-{prev}")
            start = prev = v
        out.append(str(start) if start == prev else f"{start}-{prev}")
        return ",".join(out)

    def _display_port(self, toks):
        """display port vlan：AC6508 默认 12 口全部 hybrid / PVID 1。"""
        if toks and toks[0].lower() != "vlan":
            self._p("Error: Unrecognized command found at '^' position.")
            return
        self._p("Port                        Link Type    PVID  Trunk VLAN List")
        self._p("-" * 79)
        for idx in range(self.cfg.port_count):
            p = dict(_default_port())
            p.update(self.cfg.ports.get(idx) or {})
            lt = p.get("link_type") or "hybrid"
            if lt == "trunk":
                trunk = ("all" if p.get("trunk_all")
                         else self._vlan_ranges(p.get("trunk") or []))
            elif lt == "hybrid":
                trunk = self._vlan_ranges(p.get("tagged") or p.get("trunk") or [])
            else:
                trunk = "-"
            self._p(f"{_port_name(idx):<28}{lt:<13}"
                    f"{p.get('pvid', 1):<6}{trunk}")
        self._p("")

    def _ip_pool_display(self, toks):
        """display ip pool [name <name>]：默认输出地址统计，按名查配置。"""
        pools = self.cfg.pools or {}
        name = None
        if len(toks) >= 2 and toks[0].lower() == "name":
            name = toks[1]
        if name is not None:
            p = pools.get(name)
            if p is None:
                self._p("Info: This pool does not exist.")
                return
            dns = p.get("dns") or []
            dns_s = (dns if isinstance(dns, str)
                     else " ".join(str(x) for x in dns))
            self._p(f"IP pool name                         : {name}")
            self._p(f"  Network                            : "
                    f"{p.get('network') or '-'} mask {p.get('mask') or '-'}")
            self._p(f"  Gateway-list                       : "
                    f"{p.get('gateway') or '-'}")
            self._p(f"  DNS-list                           : {dns_s or '-'}")
            self._p(f"  Option 43                          : "
                    f"{p.get('option43') or '-'}")
            return
        total = 0
        for p in pools.values():
            if not (p or {}).get("network"):
                continue
            mask = str((p or {}).get("mask") or 24)
            try:
                prefix = int(mask) if mask.isdigit() else 24
                size = 1 << (32 - prefix) if 0 < prefix <= 32 else 0
                total += max(size - 2, 0)
            except Exception:
                pass
        self._p("")
        self._p("  IP address Statistic")
        self._p(f"    Total       :{total}")
        self._p(f"    Used        :0          Idle        :{total}")
        self._p("    Expired     :0          Conflict    :0          Disabled  :0")

    def _vlan_members(self, vid):
        untag, tagged = [], []
        for idx in range(self.cfg.port_count):
            p = dict(_default_port())
            p.update(self.cfg.ports.get(idx) or {})
            lt = p.get("link_type") or "hybrid"
            if lt == "trunk":
                if p.get("trunk_all") or vid in (p.get("trunk") or []):
                    tagged.append(idx)
                if vid == p.get("pvid", 1):
                    untag.append(idx)
            elif lt == "hybrid":
                if vid == p.get("pvid", 1):
                    untag.append(idx)
                if vid in (p.get("tagged") or p.get("trunk") or []):
                    tagged.append(idx)
            else:
                if vid == p.get("pvid", 1):
                    untag.append(idx)
        return untag, tagged

    def _print_port_pairs(self, prefix, indexes):
        names = [_port_name(i) for i in indexes]
        if not names:
            self._p(prefix.rstrip())
            return
        for i in range(0, len(names), 2):
            head = prefix if i == 0 else " " * len(prefix)
            line = head + f"{names[i]:<28}"
            if i + 1 < len(names):
                line += names[i + 1]
            self._p(line.rstrip())

    def _vlan_table(self, vid_filter=None):
        """display vlan / display vlan <id>：AC6508 V200R022C00SPC100 格式。"""
        all_vids = set(self.cfg.vlans) | {1}
        if vid_filter is not None:
            if vid_filter not in all_vids:
                self._p("Error: The VLAN does not exist.")
                return
            vids = {vid_filter}
        else:
            vids = all_vids
        self._p("* : management-vlan")
        self._p("-" * 21)
        self._p(f"The total number of vlans is : {len(vids)}")
        self._p("VLAN ID Type         Status   MAC Learning Broadcast/Multicast/Unicast Property")
        self._p("-" * 80)
        for vid in sorted(vids):
            self._p(f"{vid:<8}{'common':<13}{'enable':<9}{'enable':<13}"
                    "forward   forward   forward default")
        if vid_filter is None:
            return
        untag, tagged = self._vlan_members(vid_filter)
        self._p("-" * 19)
        self._print_port_pairs("Untagged      Port: ", untag)
        if tagged:
            self._print_port_pairs("Tagged        Port: ", tagged)
        self._p("-" * 19)
        self._print_port_pairs("Active Untag  Port: ", untag)
        self._p("-" * 21)
        self._p(f"{'Interface':<28}Physical")
        for idx in range(self.cfg.port_count):
            p = dict(_default_port())
            p.update(self.cfg.ports.get(idx) or {})
            phy = "UP" if p.get("up") else "DOWN"
            self._p(f"{_port_name(idx):<28}{phy}")
        self._p("")

    def _display(self, toks):
        if not toks:
            self._p("Error: Incomplete command found at '^' position.")
            return
        sub = toks[0].lower()
        name = self._match(sub, ("ap", "station", "vap", "ssid-profile",
                                 "security-profile", "vap-profile", "ap-group",
                                 "current-configuration", "this", "version",
                                 "wlan", "radio", "interface", "ip", "vlan",
                                 "port"))
        if name == "ap" and len(toks) > 1 and toks[1].lower().startswith(
                "online-fail"):
            rows = [r for r in self.ap_rows() if r.get("state") != "nor"]
            if len(toks) > 3 and toks[2].lower() == "mac":
                want = toks[3].replace(".", "-").replace(":", "-").lower()
                rows = [r for r in rows
                        if str(r.get("mac", "")).replace(".", "-")
                        .replace(":", "-").lower() == want]
            self._p(f"Total APs: {len(rows)} Total records: {len(rows)}")
            self._p("MAC              Last fail time          Reason")
            for r in rows:
                self._p(f'{r.get("mac", ""):<17}'
                        f'{r.get("fail_time", "20XX-11-26/09:43:43"):<25}'
                        f'{r.get("fail_reason") or "The AP is not in the MAC whitelist"}')
        elif name == "ap":
            # 真机 AC6605 V200R010C00 的 display ap 语法：
            #   display ap { all | ap-group <name> }
            #   display ap [ ap-group <name> ] by-ssid <ssid>
            #   display ap by-state <state> [ ap-group <name> ]
            arg = toks[1].lower() if len(toks) > 1 else ""
            if arg in ("all", ""):
                self._ap_all()
            elif arg == "ap-group" and len(toks) > 2:
                self._ap_filtered(group=toks[2])
            elif arg == "by-state" and len(toks) > 2:
                self._ap_filtered(state=toks[2])
            elif arg == "by-ssid" and len(toks) > 2:
                rest = toks[3:]
                grp = rest[1] if len(rest) > 1 and rest[0].lower() == "ap-group" else None
                self._ap_filtered(ssid=toks[2], group=grp)
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif name == "vlan":
            arg = toks[1] if len(toks) > 1 else ""
            if arg.isdigit():
                self._vlan_table(int(arg))
            else:
                self._vlan_table()
        elif name == "port":
            self._display_port(toks[1:])
        elif name == "station":
            if len(toks) > 1 and toks[1].lower().startswith("roam"):
                # display station roam-track sta-mac 00E0-FC1D-EA9B
                mac = toks[-1] if "-" in toks[-1] or ":" in toks[-1] else ""
                self._roam_track(mac)
            else:
                self._sta_all()
        elif name == "vap":
            self._vap_all()
        elif name in ("ssid-profile", "security-profile", "vap-profile",
                      "ap-group"):
            self._profile_display(name, toks[1:])
        elif name == "wlan":
            # AC6508 V200R022C00SPC100 真机不支持 display wlan ...
            self._p("Error: Unrecognized command found at '^' position.")
        elif name == "radio":
            if len(toks) > 1 and toks[1].lower() == "all":
                self._radio_all()
            else:
                self._p("Error: Incomplete command found at '^' position.")
        elif name in ("current-configuration", "this"):
            self._p("")
            for ln in self.cfg.text().splitlines():
                self._p(ln)
            for ln in self.svc_text():
                self._p(ln)
            self._p("")
        elif name == "version":
            for ln in AC6508_VERSION_OUTPUT.splitlines():
                self._p(ln)
        elif name == "interface":
            for ln in self.cmd_display_interface_brief().splitlines():
                self._p(ln)
        elif name == "ip":
            # display ip pool / display ip interface brief / routing-table
            if len(toks) > 1 and toks[1].lower() == "pool":
                self._ip_pool_display(toks[2:])
            elif len(toks) > 1 and toks[1].lower().startswith("int"):
                self._p("Interface                   IP Address/Mask      "
                        "Physical   Protocol")
                for vid in sorted(self.cfg.vlanifs):
                    v = self.cfg.vlanifs[vid]
                    ip, mask = v.get("ip"), v.get("mask") or "255.255.255.0"
                    if ip:
                        self._p(f"Vlanif{vid:<20}"
                                f"{ip + '/' + str(_len(mask)):<21}"
                                "up         up")
                lb = self.cfg.loopback or {}
                if lb.get("ip"):
                    self._p(f"LoopBack0                   "
                            f"{lb['ip'] + '/32':<21}up         up(s)")
            else:
                self._p("Route Flags: R - relay, D - download to fib")
                self._p("-" * 79)
                self._p("Routing Tables: Public")
                self._p("Destination/Mask    Proto   Pre  Cost      "
                        "Flags NextHop         Interface")
                import ipaddress as _ip
                for vid in sorted(self.cfg.vlanifs):
                    v = self.cfg.vlanifs[vid]
                    if not v.get("ip"):
                        continue
                    plen = _len(v.get("mask") or "255.255.255.0")
                    net = _ip.IPv4Network(f'{v["ip"]}/{plen}', strict=False)
                    self._p(f"{v['ip']}/32        Direct  0    0           "
                            f"D   127.0.0.1       Vlanif{vid}")
                    self._p(f"{net.network_address}/{plen}"
                            f"{'':<10}Direct  0    0           "
                            f"D   {v['ip']:<15} Vlanif{vid}")
                lb = self.cfg.loopback or {}
                if lb.get("ip"):
                    self._p(f"{lb['ip']}/32        Direct  0    0           "
                            "D   127.0.0.1       LoopBack0")
                for r in self.cfg.routes:
                    self._p(f'{r["net"]}/{_len(r["mask"])}'
                            f"{'':<10}Static  60   0           "
                            f"D   {r['gw']:<15} Vlanif1")
        else:
            self._p("Error: Unrecognized command found at '^' position.")

    @staticmethod
    def _table(header_tokens, base_widths, rows):
        """按表头和实际单元格内容生成对齐文本；空表时与真机最小表头一致。"""
        header = list(header_tokens)
        norm = [[str(c) for c in row] for row in rows]
        widths = []
        for i in range(len(header) - 1):
            cells = [len(header[i])] + [len(r[i]) for r in norm if i < len(r)]
            widths.append(max(base_widths[i],
                              (max(cells) + 1) if cells else 0))

        def fmt(cols):
            out = []
            for i, c in enumerate(cols):
                out.append(c.ljust(widths[i]) if i < len(widths)
                           else c)
            return "".join(out)

        return [fmt(header)] + [fmt(r) for r in norm]

    def _ap_all(self, rows=None):
        if rows is None:
            rows = self.ap_rows()
        sep = "-" * 87
        rows = list(rows)
        if not rows:
            self._p(sep)
            self._p("ID   MAC            Name  Group  IP  Type  State  STA  "
                    "Uptime ExtraInfo")
            self._p(sep)
            self._p("Total: 0")
            return
        cols = []
        for r in rows:
            cols.append([
                r.get("ap_id", 0), r.get("mac", ""), r.get("name", ""),
                r.get("group", ""), r.get("ip") or "-",
                r.get("type") or "AP", r.get("state", ""),
                r.get("sta", 0), r.get("uptime", "-"),
                r.get("extra") or "",
            ])
        lines = self._table(
            ["ID", "MAC", "Name", "Group", "IP", "Type", "State", "STA",
             "Uptime", "ExtraInfo"],
            [5, 15, 6, 7, 4, 6, 7, 5, 7], cols)
        self._p("-" * max(87, max(len(x) for x in lines)))
        for ln in lines:
            self._p(ln)
        self._p("-" * max(87, max(len(x) for x in lines)))
        self._p(f"Total: {len(rows)}")

    def _ap_filtered(self, group=None, state=None, ssid=None):
        rows = self.ap_rows()
        if group:
            rows = [r for r in rows
                    if str(r.get("group", "")).lower() == group.lower()]
        if state:
            want = {"normal": "nor", "nor": "nor"}.get(state.lower(),
                                                              state.lower())
            rows = [r for r in rows
                    if str(r.get("state", "")).lower() == want]
        if ssid:
            rows = [r for r in rows
                    if str(r.get("ssid", "")).lower() == ssid.lower()]
        self._ap_all(rows)

    def _sta_all(self):
        rows = list(self.sta_rows())
        sep = "-" * 106
        self._p("Rf/WLAN: Radio ID/WLAN ID")
        self._p("Rx/Tx: link receive rate/link transmit rate(Mbps)")
        counts = {"2.4G": 0, "5G": 0, "6G": 0}
        cols = []
        for r in rows:
            band = str(r.get("band") or "5G")
            if band in counts:
                counts[band] += 1
            cols.append([
                r.get("mac", ""), r.get("ap_id", ""), r.get("ap_name", ""),
                r.get("rf_wlan") or "1/1", band, r.get("type") or "11ac",
                r.get("rx_tx") or "866", r.get("rssi") or "-",
                r.get("vlan", 0), r.get("ip") or "-", r.get("ssid", ""),
            ])
        headers = ["STA MAC", "AP ID", "Ap name", "Rf/WLAN", "Band", "Type",
                   "Rx/Tx", "RSSI", "VLAN", "IP address", "SSID"]
        widths = [17, 6, 9, 9, 6, 6, 11, 6, 6, 17]
        if not rows:
            self._p(sep)
            self._p("STA MAC          AP ID Ap name  Rf/WLAN  Band  Type  "
                    "Rx/Tx      RSSI  VLAN  IP address       SSID")
            self._p(sep)
        else:
            lines = self._table(headers, widths, cols)
            sep = "-" * max(106, max(len(x) for x in lines))
            self._p(sep)
            for ln in lines:
                self._p(ln)
            self._p(sep)
        self._p(f"Total: {len(rows)} 2.4G: {counts['2.4G']} "
                f"5G: {counts['5G']} 6G: {counts['6G']}")

    def _roam_track(self, mac=""):
        mac = mac.replace(".", "-").lower()
        hits = [r for r in self.sta_rows()
                if r.get("mac", "").lower() == mac]
        row = hits[0] if hits else None
        if not row:
            self._p(f"Info: The station {mac} does not exist.")
            return
        self._p(f'Access SSID: {row.get("ssid", "")}')
        self._p("Rx/Tx:link receive rate/link transmit rate(Mbps)")
        self._p("z:Zero Roam c:PMK Cache Roam r:802.11r Roam")
        self._p("L2/L3  BSSID             AC IP           TIME")
        for ev in row.get("roam") or []:
            self._p(f'{ev.get("type", "L3"):<6} {ev.get("bssid", ""):<17} '
                    f'{ev.get("ac_ip", ""):<15} {ev.get("time", "")}')
        self._p("Number: " + str(len(row.get("roam") or [])))

    def _vap_all(self):
        rows = [r for r in self.ap_rows() if r.get("ssid")]
        sep = "-" * 75
        self._p("Info: This operation may take a few seconds, please wait.")
        self._p("WID : WLAN ID")
        auth_names = {"open": "Open", "wpa2": "WPA2-PSK",
                      "wpa-wpa2": "WPA-WPA2+PSK+AES"}
        cols = []
        for r in rows:
            auth = r.get("auth_type")
            if not auth:
                policy, _ = self.cfg.vap_security(r.get("group") or "")
                auth = auth_names.get(policy, "Open")
            status = r.get("vap_status") or (
                "ON" if str(r.get("state", "")) in ("nor", "up", "fat")
                else "OFF")
            cols.append([
                r.get("ap_id", ""), r.get("name", ""),
                r.get("radio", 0), r.get("wlan", 1),
                r.get("bssid", ""), status, auth, r.get("sta", 0),
                r.get("ssid", ""),
            ])
        headers = ["AP ID", "AP name", "RfID", "WID", "BSSID", "Status",
                   "Auth type", "STA", "SSID"]
        widths = [6, 9, 5, 5, 15, 8, 11, 6]
        if not rows:
            self._p(sep)
            self._p("AP ID AP name  RfID WID  BSSID          Status  "
                    "Auth type  STA   SSID")
            self._p(sep)
        else:
            lines = self._table(headers, widths, cols)
            sep = "-" * max(75, max(len(x) for x in lines))
            self._p(sep)
            for ln in lines:
                self._p(ln)
            self._p(sep)
        self._p(f"Total: {len(rows)}")

    @staticmethod
    def _wlan_security_label(policy):
        return {"open": "Open", "wpa2": "WPA2-PSK",
                "wpa-wpa2": "WPA-WPA2+PSK+AES"}.get(
                    str(policy or "open"), str(policy or "open"))

    def _wlan_rows(self):
        rows = []
        for gname in sorted(self.cfg.ap_groups):
            g = self.cfg.ap_groups.get(gname) or {}
            for v in g.get("vaps") or []:
                pname = str(v.get("profile") or "")
                prof = self.cfg.vap_profiles.get(pname) or {}
                sp = self.cfg.ssid_profiles.get(
                    prof.get("ssid_profile") or "") or {}
                sec_name = prof.get("sec_profile") or ""
                sec = self.cfg.sec_profiles.get(sec_name) or {}
                try:
                    wid = int(v.get("wlan", 1))
                except (TypeError, ValueError):
                    wid = 0
                rows.append({
                    "wid": wid,
                    "ssid": sp.get("ssid") or self.cfg.ssid or DEFAULT_SSID,
                    "profile": pname,
                    "ssid_profile": prof.get("ssid_profile") or "",
                    "sec_profile": sec_name,
                    "security": self._wlan_security_label(
                        sec.get("policy") or "open"),
                    "vlan": prof.get("vlan") or 0,
                    "forward": prof.get("forward") or "direct-forward",
                    "group": gname,
                    "radio": v.get("radio", 0),
                })
        return rows

    def _wlan_all(self):
        rows = self._wlan_rows()
        self._p(f"Total: {len(rows)}")
        if not rows:
            return
        cols = [[r["wid"], r["ssid"], r["profile"], r["vlan"],
                 r["security"], r["forward"], r["group"], r["radio"]]
                for r in rows]
        lines = self._table(
            ["WID", "SSID", "VAP Profile", "VLAN", "Security",
             "Forward", "AP Group", "Radio"],
            [5, 8, 11, 6, 10, 15, 10, 5], cols)
        for ln in lines:
            self._p(ln)

    def _wlan_detail(self, wid_s):
        if not str(wid_s).isdigit():
            self._p("Error: Unrecognized command found at '^' position.")
            return
        wid = int(wid_s)
        rows = [r for r in self._wlan_rows() if r["wid"] == wid]
        if not rows:
            self._p(f"Info: The WLAN {wid} does not exist.")
            return
        for i, r in enumerate(rows):
            if i:
                self._p("")
            self._p(f"WLAN ID                       : {r['wid']}")
            self._p(f"SSID                          : {r['ssid']}")
            self._p(f"SSID profile                  : "
                    f"{r['ssid_profile'] or '-'}")
            self._p(f"Security profile              : "
                    f"{r['sec_profile'] or '-'}")
            self._p(f"Security policy               : {r['security']}")
            self._p(f"VAP profile                   : {r['profile'] or '-'}")
            self._p(f"Service VLAN                  : {r['vlan']}")
            self._p(f"Forward mode                  : {r['forward']}")
            self._p(f"AP group                      : {r['group']} "
                    f"(radio {r['radio']})")

    def _radio_all(self):
        """display radio all：AC6508 真机为 AP 射频运行状态表（不是模板表）。"""
        self._p("Info: This operation may take a few seconds. Please wait for a moment.done.")
        for ln in (
            "CH/BW:Channel/Bandwidth",
            "CE:Current EIRP (dBm)",
            "ME:Max EIRP (dBm)",
            "CU:Channel utilization",
            "ST:Status",
            "WM:Working mode (normal/monitor/monitor dual-band-scan/monitor proxy dual-band-scan)",
        ):
            self._p(ln)
        sep = "-" * 94
        self._p(sep)
        self._p("AP ID Name  RfID  Band  Type    ST  CH/BW          CE/ME   STA    CU    WM")
        self._p(sep)
        rows = []
        for r in self.ap_rows():
            if str(r.get("state", "")).lower() not in ("nor", "normal", "up", "fat"):
                continue
            for rfid, band in ((0, "2.4G"), (1, "5G")):
                rows.append([
                    r.get("ap_id", ""), r.get("name", ""), rfid, band,
                    r.get("type") or "-", "up", r.get("ch_bw") or "-",
                    r.get("eirp") or "-", r.get("sta", 0), "-", "normal",
                ])
        if rows:
            for row in rows:
                self._p(f"{str(row[0]):<6} {str(row[1]):<6} {row[2]:<5} "
                        f"{row[3]:<5} {str(row[4]):<7} {row[5]:<3} "
                        f"{str(row[6]):<14} {str(row[7]):<7} {str(row[8]):<6} "
                        f"{str(row[9]):<5} {row[10]}")
        self._p(sep)
        self._p(f"Total:{len(rows)}")

    _PROFILE_MISSING = {
        "ssid-profile": "The SSID profile does not exist.",
        "security-profile": "The security profile does not exist.",
        "vap-profile": "The VAP profile does not exist.",
        "ap-group": "The AP group does not exist.",
    }

    def _profile_entries(self, kind):
        """返回 (name, data, is_default) 列表；真机自带默认模板。"""
        cfg = self.cfg
        if kind == "ssid-profile":
            raw = cfg.ssid_profiles
            defaults = {"default": {"ssid": DEFAULT_SSID}}
        elif kind == "security-profile":
            raw = cfg.sec_profiles
            defaults = {"default": {}, "default-wds": {}, "default-mesh": {}}
        elif kind == "vap-profile":
            raw = cfg.vap_profiles
            defaults = {"default": {"forward": "direct-forward", "vlan": 1,
                                    "ssid_profile": "", "sec_profile": ""}}
        else:
            raw = cfg.ap_groups
            defaults = {"default": {"vaps": []}}
        out = []
        for n, dval in defaults.items():
            if n in raw:
                out.append((n, raw[n], False))
            else:
                out.append((n, dval, True))
        for n in sorted(raw):
            if n not in defaults:
                out.append((n, raw[n], False))
        return out

    def _profile_refs(self, name):
        return sum(1 for g in self.cfg.ap_groups.values()
                   for v in (g.get("vaps") or [])
                   if str(v.get("profile") or "") == name)

    def _profile_display(self, kind, args):
        if not args:
            self._p("Error: Incomplete command found at '^' position.")
            return
        sub = args[0].lower()
        if sub == "all":
            self._profile_list(kind)
            return
        if sub == "name":
            if len(args) < 2:
                self._p("Error: Incomplete command found at '^' position.")
                return
            self._profile_detail(kind, args[1])
            return
        self._p("Error: Unrecognized command found at '^' position.")

    def _profile_detail(self, kind, name):
        entries = {n: (data, is_def) for n, data, is_def in
                   self._profile_entries(kind)}
        if name not in entries:
            self._p("Info: " + self._PROFILE_MISSING[kind])
            return
        data, _is_def = entries[name]
        if kind == "ssid-profile":
            self._p("-" * 67)
            self._p("Profile ID                              : 0")
            self._p(f"SSID                                    : {data.get('ssid') or DEFAULT_SSID}")
            self._p("SSID hide                               : disable")
            self._p("Association timeout(min)                : 5")
            self._p("Max STA number                          : 64")
            self._p("Beacon 2.4G rate(Mbps)                  : 5.5")
            self._p("Beacon 5G rate(Mbps)                    : 6")
            self._p("Beacon 6G rate(Mbps)                    : 6")
        elif kind == "security-profile":
            self._p("-" * 60)
            pol = data.get("policy")
            self._p("Security policy               : "
                    + ("-" if not pol else self._wlan_security_label(pol)))
            self._p("Encryption                    : "
                    + ("-" if not pol else "AES"))
        elif kind == "vap-profile":
            self._p("-" * 80)
            self._p("Profile ID                                      : 0")
            self._p("Service mode                                    : enable")
            self._p("Type                                            : service")
            self._p("Forward mode                                    : "
                    + str(data.get("forward") or "direct-forward"))
            self._p("Service VLAN ID                                 : "
                    + str(data.get("vlan") or 0))
        else:
            self._p("-" * 87)
            self._p("AP IP version              : all")
            self._p("AP system profile          : default")
            self._p(f"Regulatory domain profile  : {data.get('reg') or 'default'}")
            self._p("WIDS profile               : default")
            self._p("AP wired port profile")
            for i in ("FE0", "FE1", "FE2", "FE3", "GE0", "XGE0"):
                self._p(f" Interface {i:<14} : default")

    def _profile_list(self, kind):
        cfg = self.cfg
        entries = self._profile_entries(kind)
        if kind == "ssid-profile":
            sep = "-" * 63
            self._p(sep)
            self._p("Profile name  Beacon 2.4G/5G/6G rate(Mbps)  Reference  SSID")
            self._p(sep)
            for n, p, is_def in entries:
                ref = 1 if is_def or n == "default" else sum(
                    1 for vp in cfg.vap_profiles.values()
                    if str(vp.get("ssid_profile") or "") == n)
                self._p(f"{n:<13} {'5.5/6/6':<35} {ref:<10} {p.get('ssid') or n}")
            self._p(sep)
            self._p(f"Total:{len(entries)}")
        elif kind == "security-profile":
            sep = "-" * 60
            self._p(sep)
            self._p("Profile name                         Reference")
            self._p(sep)
            for n, _p, is_def in entries:
                ref = 1 if is_def or n in ("default", "default-wds", "default-mesh") \
                    else sum(1 for vp in cfg.vap_profiles.values()
                             if str(vp.get("sec_profile") or "") == n)
                self._p(f"{n:<36} {ref}")
            self._p(sep)
            self._p(f"Total: {len(entries)}")
        elif kind == "vap-profile":
            self._p("FMode   : Forward mode")
            self._p("STA U/D : Rate limit client up/down")
            self._p("VAP U/D : Rate limit VAP up/down")
            self._p("BR2G/5G/6G : Beacon 2.4G/5G/6G rate")
            sep = "-" * 112
            self._p(sep)
            self._p("Name     FMode    Type     VLAN    AuthType  STA U/D(Kbps)  VAP U/D(Kbps)  BR2G/5G/6G(Mbps)  Reference  SSID")
            self._p(sep)
            for n, p, is_def in entries:
                if is_def:
                    self._p("default  direct   service  VLAN 1  -         -/-            -/-            5.5/6/6           0          HUAWEI-WLAN")
                    continue
                fwd = "tunnel" if "tunnel" in str(p.get("forward", "")) else "direct"
                vlan = str(p.get("vlan") or 0)
                auth = "-"
                sec = cfg.sec_profiles.get(str(p.get("sec_profile") or "")) or {}
                if sec.get("policy"):
                    auth = self._wlan_security_label(sec["policy"])
                ssid = "-"
                sp = cfg.ssid_profiles.get(str(p.get("ssid_profile") or "")) or {}
                if sp.get("ssid"):
                    ssid = sp["ssid"]
                ref = self._profile_refs(n)
                self._p(f"{n:<9}{fwd:<9}service  VLAN {vlan:<2} "
                        f"{auth:<10}-/-            -/-            5.5/6/6           "
                        f"{ref:<10} {ssid}")
            self._p(sep)
            self._p(f"Total: {len(entries)}")
        else:
            sep = "-" * 87
            self._p(sep)
            self._p("Name                                APs")
            self._p(sep)
            for n, _g, _d in entries:
                cnt = sum(1 for apr in cfg.aps.values()
                          if str(apr.get("group") or "default") == n)
                self._p(f"{n:<36}{cnt}")
            self._p(sep)
            self._p(f"Total: {len(entries)}")

    # ---------- 帮助 ----------
    def _help_list(self, table, prefix, buf, pos):
        self.out.append("?")
        self._p("")
        for cmd, desc in table:
            if prefix and not cmd.startswith(prefix):
                continue
            self._p(f"  {cmd:<28} {desc}")
        self.out.append(self.prompt() + " " + buf)
        back = len(buf) - pos
        if back > 0:
            self.out.append(f"\x1b[{back}D")

    def help(self, buf="", pos=None):
        self.help_with_tree(buf, pos)

    def complete(self, buf, pos):
        return self.complete_with_tree(buf, pos)

    def attach_tree(self, model: str) -> None:
        super().attach_tree(model)
        from . import ops_ac
        if getattr(self, "handlers", None) is not None:
            ops_ac.install(self)

    def _on_reconcile(self):
        """M5 事务提交后的统一 reconcile：落盘由事务完成，这里只通知观察者。"""
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    def _changed(self):
        self.cfg.enabled = True
        self.cfg.save()
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass


def _parse_vlan_list(text):
    out = set()
    for part in str(text).split():
        if "-" in part:
            try:
                a, b = part.split("-", 1)
                out.update(range(int(a), int(b) + 1))
            except ValueError:
                continue
        elif part.isdigit():
            out.add(int(part))
    return out


def _len(mask):
    try:
        import ipaddress
        return ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen
    except Exception:
        return 24
