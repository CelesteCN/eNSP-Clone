"""软件交换机：ENSP-LSW 的 VRP 子集 + VLAN 感知的二层转发。

eNSP Pro 的交换机不跑容器（省内存），这里用纯 Python 实现三块：
  * SwitchConfig  端口 VLAN 配置，落盘到 data/switches/<id>.json
  * SwitchCLI     system-view / vlan / interface / port ... 常用命令
  * VlanRelay     按端口 VLAN 转发，等价于交换机内部的二层交换

交换机端口本身没有容器，也没有 veth：真正接到转发器上的只有路由器 / PC /
STA 的宿主机 stub，以及云的 WAN 上联口。VLAN 的连通关系在 build() 里按
「设备内部全通 + 链路两端 VLAN 都允许」算出来，每个 VLAN 一张并查集。
"""
from __future__ import annotations

import functools
import hashlib
import ipaddress
import re
import json
import random
import select
import socket
import struct
import threading
import time
from pathlib import Path

from .cli_line import LineEditor
from .cli_svc import SvcMixin
from .cmdtree_svc import TreeMixin

# 端口默认配置：access，VLAN 1
def _default_port():
    return {
        "link_type": "access",
        "pvid": 1,
        "trunk": [1],
        "trunk_all": False,
        "tagged": [],
        "untagged": [1],
        "shutdown": False,
        "desc": "",
        # portswitch=False 表示 undo portswitch 后的三层口
        "portswitch": True,
        "ip": "",
        "mask": "",
        # STP：0 = 自动（默认 20000），edged 只在接终端的口上打开
        "stp_cost": 0,
        "stp_edged": False,
        # 端口隔离：只存配置，转发层的隔离行为本克隆版暂未模拟
        "isolate": False,
    }


def _default_vlanif():
    """Vlanif 默认值：除了 IP，还记着 DHCP 是怎么服务的。"""
    return {"ip": "", "mask": "", "shutdown": False,
            "dhcp": "",        # "" / interface / relay / global
            "relay": "",       # dhcp relay server-ip
            "gw_list": [],     # dhcp server gateway-list
            "option43": "",    # dhcp server option 43 sub-option 2 ip-address
            "client": False}   # ip address dhcp-alloc


def _hwaddr(dev_id):
    """按设备 id 生成固定的 MAC（二层实验里要能对上 ARP 表）。"""
    h = hashlib.md5(str(dev_id).encode()).digest()
    return "fa:cf:%02x:%02x:%02x:%02x" % (h[0] & 0x7f, h[1], h[2], h[3])


def _mask_len(mask):
    try:
        return ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen
    except Exception:
        return 24


def _mac_bytes(text):
    return bytes.fromhex(str(text).replace(":", "").replace("-", ""))


def _csum(data):
    if len(data) % 2:
        data += b"\x00"
    s = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while s >> 16:
        s = (s & 0xffff) + (s >> 16)
    return (~s) & 0xffff


def _arp_request(src_mac, src_ip, dst_ip, target_mac=None):
    dst = target_mac or _MAC_BCAST
    payload = (struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + src_mac +
               socket.inet_aton(src_ip) + b"\x00" * 6 +
               socket.inet_aton(dst_ip))
    return (dst + src_mac + b"\x08\x06" + payload).ljust(60, b"\x00")


def _icmp_echo(src_mac, dst_mac, src_ip, dst_ip, ident, seq, size=56):
    data = bytes((i & 0xff) for i in range(size - 8))
    icmp = struct.pack("!BBHHH", 8, 0, 0, ident & 0xffff, seq & 0xffff) + data
    icmp = icmp[:2] + _csum(icmp).to_bytes(2, "big") + icmp[4:]
    total = 20 + len(icmp)
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, total, ident & 0xffff, 0,
                     64, 1, 0, socket.inet_aton(src_ip),
                     socket.inet_aton(dst_ip))
    ip = ip[:10] + _csum(ip).to_bytes(2, "big") + ip[12:]
    return dst_mac + src_mac + b"\x08\x00" + ip + icmp


_MAC_BCAST = b"\xff" * 6
_DEBUG_VLAN = 0
_DEBUG_L3 = bool(__import__("os").environ.get("ENS_DEBUG_L3"))


class SwitchConfig:
    """一台软件交换机的配置和 MAC 表（MAC 表只在内存里）。"""

    def __init__(self, dev_id, port_count, path: Path):
        self.dev_id = dev_id
        self.port_count = port_count
        self.path = path
        self.sysname = ""
        self.vlans = {1}
        self.ports = {i: _default_port() for i in range(port_count)}
        self.vlanifs = {1: _default_vlanif()}
        self.mgmt = {"ip": "", "mask": "", "shutdown": False}
        self.mac = {}          # (vlan, mac) -> (port, ts)
        self.hwaddr = _hwaddr(dev_id)
        self.stp_enabled = True
        self.stp_mode = "mstp"      # mstp / stp / rstp
        self.stp_priority = 32768
        self.stp_root = ""          # "" / primary / secondary
        self.routes = []            # [{"net","mask","gw"}]
        self.dhcp = False      # dhcp enable
        # 环回口（OSPF router-id / 测试用）：LoopBack0
        self.loopback = {"ip": "", "mask": "255.255.255.255"}
        # OSPF：{"pid", "router_id", "areas": {"0.0.0.0": [{"net","wild"}]}}
        self.ospf = {}
        # DHCP 客户端拿到的地址：vid -> {"ip","mask","gw"}
        self.dhcp_leases = {}
        self.arp = {}          # ip -> {mac, port, ts}，三层口学到的 ARP
        self.dirty = False

    # ---------- 存取 ----------
    @classmethod
    def load(cls, dev_id, port_count, path: Path):
        cfg = cls(dev_id, port_count, path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return cfg
        cfg.sysname = str(data.get("sysname") or "")
        cfg.hwaddr = str(data.get("hwaddr") or "") or _hwaddr(dev_id)
        cfg.stp_enabled = bool(data.get("stp_enabled", True))
        cfg.dhcp = bool(data.get("dhcp", False))
        lb = data.get("loopback") or {}
        cfg.loopback = {"ip": str(lb.get("ip") or ""),
                        "mask": str(lb.get("mask") or "255.255.255.255")}
        cfg.ospf = data.get("ospf") or {}
        cfg.svc = data.get("svc") or {}
        cfg.dhcp_leases = {str(k): v for k, v in
                           (data.get("dhcp_leases") or {}).items()}
        mode = str(data.get("stp_mode") or "mstp").lower()
        cfg.stp_mode = mode if mode in ("mstp", "stp", "rstp") else "mstp"
        try:
            cfg.stp_priority = int(data.get("stp_priority", 32768))
        except (TypeError, ValueError):
            cfg.stp_priority = 32768
        root = str(data.get("stp_root") or "").lower()
        cfg.stp_root = root if root in ("primary", "secondary") else ""
        for r in data.get("routes") or []:
            try:
                cfg.routes.append({"net": str(r.get("net")),
                                   "mask": str(r.get("mask")),
                                   "gw": str(r.get("gw"))})
            except Exception:
                pass
        vl = {int(v) for v in (data.get("vlans") or [1]) if str(v).isdigit()}
        cfg.vlans = vl or {1}
        m = data.get("mgmt") or {}
        cfg.mgmt = {"ip": str(m.get("ip") or ""),
                    "mask": str(m.get("mask") or ""),
                    "shutdown": bool(m.get("shutdown"))}
        for k, v in (data.get("vlanifs") or {}).items():
            try:
                vid = int(k)
            except ValueError:
                continue
            cfg.vlanifs[vid] = {
                "ip": str(v.get("ip") or ""),
                "mask": str(v.get("mask") or ""),
                "shutdown": bool(v.get("shutdown")),
                "dhcp": str(v.get("dhcp") or ""),
                "relay": str(v.get("relay") or ""),
                "gw_list": [str(x) for x in (v.get("gw_list") or [])],
                "option43": str(v.get("option43") or ""),
                "client": bool(v.get("client")),
            }
        for k, v in (data.get("ports") or {}).items():
            try:
                idx = int(k)
            except ValueError:
                continue
            if idx not in cfg.ports:
                continue
            p = cfg.ports[idx]
            p["link_type"] = v.get("link_type") if v.get("link_type") in (
                "access", "trunk", "hybrid") else "access"
            p["pvid"] = int(v.get("pvid") or 1)
            p["trunk"] = [int(x) for x in (v.get("trunk") or [1])]
            p["trunk_all"] = bool(v.get("trunk_all"))
            p["tagged"] = [int(x) for x in (v.get("tagged") or [])]
            p["untagged"] = [int(x) for x in (v.get("untagged") or [1])]
            p["shutdown"] = bool(v.get("shutdown"))
            p["desc"] = str(v.get("desc") or "")
            p["portswitch"] = bool(v.get("portswitch", True))
            p["ip"] = str(v.get("ip") or "")
            p["mask"] = str(v.get("mask") or "")
            try:
                p["stp_cost"] = int(v.get("stp_cost") or 0)
            except (TypeError, ValueError):
                p["stp_cost"] = 0
            p["stp_edged"] = bool(v.get("stp_edged"))
        return cfg

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "sysname": self.sysname,
            "hwaddr": self.hwaddr,
            "vlans": sorted(self.vlans),
            "ports": {str(i): p for i, p in self.ports.items()},
            "vlanifs": {str(k): v for k, v in self.vlanifs.items()},
            "mgmt": self.mgmt,
            "stp_enabled": self.stp_enabled,
            "stp_mode": self.stp_mode,
            "stp_priority": self.stp_priority,
            "stp_root": self.stp_root,
            "routes": self.routes,
            "dhcp": self.dhcp,
            "loopback": self.loopback,
            "ospf": self.ospf,
            "dhcp_leases": self.dhcp_leases,
            "svc": getattr(self, "svc", {}),
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(self.path)

    # ---------- 查询 ----------
    def allowed(self, idx):
        """这个端口允许通过的 VLAN 集合。"""
        p = self.ports.get(idx)
        if not p or p["shutdown"] or not p.get("portswitch", True):
            return set()
        if p["link_type"] == "access":
            return {p["pvid"]} & self.vlans
        if p["link_type"] == "trunk":
            if p["trunk_all"]:
                return set(self.vlans)
            return set(p["trunk"]) & self.vlans
        # hybrid：untagged / tagged 两份列表都要显式配
        return (set(p["tagged"]) | set(p["untagged"]) | {p["pvid"]}) \
            & self.vlans

    def allowed_vlan_ports(self, vid):
        return vid in self.vlans and any(
            vid in self.allowed(i) for i in self.ports)

    def tagged(self, idx):
        """端口是否所有 VLAN 都带标签（trunk）；hybrid 由 tagged_vlans 决定。"""
        p = self.ports.get(idx)
        return bool(p and p.get("portswitch", True)
                    and p["link_type"] == "trunk")

    def tagged_vlans(self, idx):
        """从这个端口发出去要打 VLAN 标签的集合。"""
        p = self.ports.get(idx)
        if not p or not p.get("portswitch", True):
            return set()
        if p["link_type"] == "trunk":
            return set(self.allowed(idx))
        if p["link_type"] == "hybrid":
            return set(p["tagged"]) & self.vlans
        return set()

    def vif_map(self):
        """有 IP 的 Vlanif：{vid: (ip, mask)}，给三层转发用。"""
        out = {}
        for vid, v in self.vlanifs.items():
            if v.get("ip") and not v.get("shutdown") and vid in self.vlans:
                out[vid] = (v["ip"], v.get("mask") or "255.255.255.0")
        return out

    def stp_mac(self, name=""):
        """STP 用的桥 MAC：名字带编号时按编号固定，实验里根桥才好预测。"""
        m = re.search(r"(\d+)$", str(name or ""))
        if m:
            n = int(m.group(1)) & 0xff
            return f"fa:09:ee:a3:00:{n:02x}"
        return self.hwaddr

    def is_l3(self, idx):
        p = self.ports.get(idx)
        return bool(p and not p.get("portswitch", True) and p.get("ip"))

    def route_for(self, ip):
        """查静态路由：返回 (出接口, 下一跳)，只处理默认/直连网段。"""
        try:
            dst = ipaddress.IPv4Address(ip)
        except ValueError:
            return None
        best = None
        for r in self.routes:
            try:
                net = ipaddress.IPv4Network(f"{r['net']}/{r['mask']}",
                                            strict=False)
            except ValueError:
                continue
            if dst in net and (best is None or net.prefixlen > best[0]):
                best = (net.prefixlen, r["gw"])
        if best is None:
            return None
        gw = best[1]
        port = self.l3_port_for(gw)
        if port is None:
            return None
        return port, gw

    def l3_port_for(self, ip):
        """按目的地址找二层出接口（只做直连网段）。"""
        try:
            dst = ipaddress.IPv4Address(ip)
        except ValueError:
            return None
        for i in sorted(self.ports):
            p = self.ports[i]
            if not self.is_l3(i):
                continue
            try:
                net = ipaddress.IPv4Network(f"{p['ip']}/{_mask_len(p['mask'])}",
                                            strict=False)
            except ValueError:
                continue
            if dst in net and dst != ipaddress.IPv4Address(p["ip"]):
                return i
        return None

    def config_text(self, if_name):
        lines = ["#", f"sysname {self.sysname or 'HUAWEI'}", "#"]
        if self.dhcp:
            lines = ["#", f"sysname {self.sysname or 'HUAWEI'}", "dhcp enable", "#"]
        if len(self.vlans) > 1:
            lines.append("vlan batch " + " ".join(
                str(v) for v in sorted(self.vlans) if v != 1))
            lines.append("#")
        for r in self.routes:
            lines.append(f"ip route-static {r['net']} {r['mask']} {r['gw']}")
        if self.routes:
            lines.append("#")
        for i in sorted(self.ports):
            p = self.ports[i]
            default = (p["link_type"] == "access" and p["pvid"] == 1
                       and not p["shutdown"] and not p["desc"]
                       and p.get("portswitch", True) and not p["ip"]
                       and not p.get("stp_cost") and not p.get("stp_edged")
                       and not p.get("isolate"))
            if default:
                continue
            lines.append(f"interface {if_name(i)}")
            if p["desc"]:
                lines.append(f" description {p['desc']}")
            if p["link_type"] == "access":
                lines.append(" port link-type access")
                if p["pvid"] != 1:
                    lines.append(f" port default vlan {p['pvid']}")
            elif p["link_type"] == "trunk":
                lines.append(" port link-type trunk")
                if p["pvid"] != 1:
                    lines.append(f" port trunk pvid vlan {p['pvid']}")
                allow = ("all" if p["trunk_all"]
                         else " ".join(str(v) for v in sorted(p["trunk"])))
                lines.append(f" port trunk allow-pass vlan {allow}")
            else:
                lines.append(" port link-type hybrid")
                lines.append(f" port hybrid pvid vlan {p['pvid']}")
                if p["tagged"]:
                    lines.append(" port hybrid tagged vlan " + " ".join(
                        str(v) for v in sorted(p["tagged"])))
                if p["untagged"]:
                    lines.append(" port hybrid untagged vlan " + " ".join(
                        str(v) for v in sorted(p["untagged"])))
            if not p.get("portswitch", True):
                lines.append(" undo portswitch")
                if p["ip"]:
                    lines.append(f" ip address {p['ip']} "
                                 f"{_mask_len(p['mask'])}")
            if p.get("stp_cost"):
                lines.append(f" stp cost {p['stp_cost']}")
            if p.get("stp_edged"):
                lines.append(" stp edged-port enable")
            if p.get("isolate"):
                lines.append(" port-isolate enable")
            if p["shutdown"]:
                lines.append(" shutdown")
            lines.append("#")
        m = self.mgmt
        if m.get("ip") or m.get("shutdown"):
            lines.append("interface MEth0/0/0")
            if m.get("ip"):
                lines.append(f" ip address {m['ip']} {m.get('mask') or '255.255.255.0'}")
            if m.get("shutdown"):
                lines.append(" shutdown")
            lines.append("#")
        for vid in sorted(self.vlanifs):
            v = self.vlanifs[vid]
            if (not v.get("ip") and not v.get("shutdown")
                    and not v.get("dhcp")):
                continue
            lines.append(f"interface Vlanif{vid}")
            if v.get("ip"):
                lines.append(f" ip address {v['ip']} {v.get('mask') or '255.255.255.0'}")
            if v.get("client"):
                lines.append(" ip address dhcp-alloc")
            if v.get("dhcp"):
                lines.append(f" dhcp select {v['dhcp']}")
            if v.get("relay"):
                lines.append(f" dhcp relay server-ip {v['relay']}")
            for g in (v.get("gw_list") or []):
                lines.append(f" dhcp server gateway-list {g}")
            if v.get("option43"):
                lines.append(" dhcp server option 43 sub-option 2 ip-address "
                             + v["option43"])
            if v.get("shutdown"):
                lines.append(" shutdown")
            lines.append("#")
        lb = self.loopback or {}
        if lb.get("ip"):
            lines.append("interface LoopBack0")
            lines.append(f' ip address {lb["ip"]} {lb.get("mask") or "255.255.255.255"}')
            lines.append("#")
        if self.ospf:
            lines.append(f'ospf {self.ospf.get("pid", 1)}')
            if self.ospf.get("router_id"):
                lines.append(f' router-id {self.ospf["router_id"]}')
            for area, nets in (self.ospf.get("areas") or {}).items():
                lines.append(f" area {area}")
                for n in nets:
                    lines.append(f'  network {n["net"]} {n["wild"]}')
            lines.append("#")
        lines.append("return")
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 生成树（STP/RSTP，实例 0）
# ---------------------------------------------------------------------------

DEFAULT_PATH_COST = 20000


def _mac_sort_key(mac):
    try:
        return _mac_bytes(mac)
    except ValueError:
        return b"\x00" * 6


def _bridge_id(priority, mac):
    text = str(mac).replace(":", "").replace("-", "")
    text = "".join(c for c in text if c in "0123456789abcdefABCDEF")
    text = text.lower().ljust(12, "0")[:12]
    return f"{priority}.{text[0:4]}-{text[4:8]}-{text[8:12]}"


def compute_stp(switches, links, port_cost, port_edged):
    """按 STP 规则算端口角色。

    switches: {dev: {"priority": int, "mac": str, "enabled": bool}}
    links:    [((dev_a, port_a), (dev_b, port_b)), ...]
    port_cost(dev, port) -> int，port_edged(dev, port) -> bool

    返回 {dev: {"bridge", "root", "erpc", "rootport", "ports": {port: {...}}}}
    """
    res = {}
    for did, sw in switches.items():
        prio = sw["priority"]
        res[did] = {
            "bridge": _bridge_id(prio, sw["mac"]),
            "root": _bridge_id(prio, sw["mac"]),
            "erpc": 0, "rootport": None, "ports": {},
            "priority": prio,
        }
    active = {d for d, sw in switches.items() if sw["enabled"]}
    # 先默认：有链路的端口都是指定口/转发
    for (a, pa), (b, pb) in links:
        for dev, port in ((a, pa), (b, pb)):
            if dev not in switches:
                continue
            res[dev]["ports"][port] = {
                "role": "DESI", "state": "forwarding",
                "cost": port_cost(dev, port) or DEFAULT_PATH_COST,
                "edged": bool(port_edged(dev, port)),
            }
    if not active:
        return res
    # 根桥：优先级小的，其次 MAC 小的
    root = min(active, key=lambda d: (switches[d]["priority"],
                                      _mac_sort_key(switches[d]["mac"])))
    best = {d: None for d in active}
    best[root] = (0, b"", 0, 0)
    parent = {}
    for _ in range(len(active) + 1):
        changed = False
        for (a, pa), (b, pb) in links:
            if a not in active or b not in active:
                continue
            for x, px, y, py in ((a, pa, b, pb), (b, pb, a, pa)):
                if best[y] is None:
                    continue
                cand = (best[y][0] + (port_cost(x, px) or DEFAULT_PATH_COST),
                        _mac_sort_key(switches[y]["mac"]), py + 1, px + 1)
                if best[x] is None or cand < best[x]:
                    best[x] = cand
                    parent[x] = (px, y)
                    changed = True
        if not changed:
            break
    # 根桥信息
    rmac = switches[root]["mac"]
    rprio = switches[root]["priority"]
    for d in switches:
        res[d]["root"] = _bridge_id(rprio, rmac)
        res[d]["erpc"] = best.get(d)[0] if best.get(d) else 0
        if d in parent:
            res[d]["rootport"] = parent[d][0]
    # 根端口
    for d, (port, _nb) in parent.items():
        info = res[d]["ports"].setdefault(port, {
            "role": "ROOT", "state": "forwarding",
            "cost": port_cost(d, port) or DEFAULT_PATH_COST,
            "edged": bool(port_edged(d, port))})
        info["role"] = "ROOT"
        info["state"] = "forwarding"
    # 其余链路：靠根桥一侧为指定口，另一侧阻塞
    for (a, pa), (b, pb) in links:
        if a not in active or b not in active:
            continue
        if parent.get(a, (None,))[0] == pa and parent[a][1] == b:
            continue
        if parent.get(b, (None,))[0] == pb and parent[b][1] == a:
            continue
        ka = (best[a][0], _mac_sort_key(switches[a]["mac"])) if best[a] else (1 << 30, b"")
        kb = (best[b][0], _mac_sort_key(switches[b]["mac"])) if best[b] else (1 << 30, b"")
        if ka < kb:
            win, lose = a, b
        elif kb < ka:
            win, lose = b, a
        else:
            win, lose = (a, b) if _mac_sort_key(switches[a]["mac"]) < _mac_sort_key(switches[b]["mac"]) else (b, a)
        res[win]["ports"].setdefault(pa, {"role": "DESI", "state": "forwarding",
                                          "cost": port_cost(win, pa) or DEFAULT_PATH_COST,
                                          "edged": bool(port_edged(win, pa))})
        res[win]["ports"][pa]["role"] = "DESI"
        res[win]["ports"][pa]["state"] = "forwarding"
        lp = pb if lose == b else pa
        res[lose]["ports"].setdefault(lp, {"role": "ALTE", "state": "discarding",
                                           "cost": port_cost(lose, lp) or DEFAULT_PATH_COST,
                                           "edged": bool(port_edged(lose, lp))})
        res[lose]["ports"][lp]["role"] = "ALTE"
        res[lose]["ports"][lp]["state"] = "discarding"
    # 交换机没启 STP：全部转发
    for d in switches:
        if d not in active:
            for info in res[d]["ports"].values():
                info["role"], info["state"] = "DESI", "forwarding"
    return res


# ---------------------------------------------------------------------------
# 转发器
# ---------------------------------------------------------------------------

class VlanRelay:
    """一个交换网段的 VLAN 感知转发器。

    ports[key] = {
        dev, port, stub(宿主机网口或 None), vlans:set, pvid:int,
        tagged:bool, mirror:bool, up:bool
    }
    links = [(key_a, key_b), ...]   物理链路两端
    """

    def __init__(self, name):
        self.name = name
        self.ports = {}
        self.links = []
        self._socks = {}          # sock -> key
        self._out = {}            # key -> sock
        self._stop = threading.Event()
        self._thread = None
        self._groups = {}         # vlan -> {key: gid}
        self._members = {}        # vlan -> {gid: [key]}
        self._lock = threading.Lock()
        self.mac = {}             # (vlan, mac) -> (key, ts)
        self.learn = {}           # key -> (switch_id, port) 用于 display mac-address
        self._learn_key = {}
        self._mirrors = {}
        self.learn_all = {}
        self.switch_ids = set()
        self.stats = {"in": 0, "out": 0, "drop": 0, "flood": 0}
        # 三层口（undo portswitch）用：待注入帧、ARP 表、ICMP 回包登记
        self._queue = []
        self._icmp_wait = {}
        self.arp = {}             # (dev, ip) -> {mac, port, ts}，由驱动传进来共享
        self.vifs = {}            # dev -> {vid: {"ip","mask","mac","arp":{}}}
        self.locals = {}          # dev -> {ip}：本机地址（含环回），ping 这些直接回
        self.routes = {}          # dev -> [{"net","mask","gw"}]：三层路由表（静态 + OSPF）
        self._l3_lock = threading.Lock()

    # ---------- 构建 ----------
    def add_port(self, key, **kw):
        self.ports[key] = {
            "dev": kw.get("dev"),
            "port": kw.get("port"),
            "stub": kw.get("stub"),
            "vlans": set(kw.get("vlans") or {1}),
            "pvid": int(kw.get("pvid") or 1),
            "tagged": bool(kw.get("tagged")),
            "tagged_vlans": set(kw.get("tagged_vlans") or []),
            "l3": kw.get("l3"),
            "blocked": set(kw.get("blocked") or []),
            "mirror": bool(kw.get("mirror")),
            "bridge": bool(kw.get("bridge")),
            "up": kw.get("up", True),
        }

    def add_link(self, a, b):
        self.links.append((a, b))

    def build(self):
        """算每个 VLAN 的连通分量，并给有 stub 的端口建 socket。"""
        with self._lock:
            self._rebuild()
            for key, p in self.ports.items():
                if p["mirror"]:
                    continue
                if key in self._socks.values():
                    continue
            wanted = {k for k, p in self.ports.items()
                      if p["stub"] and p["up"]}
            for key in list(self._out):
                if key not in wanted:
                    try:
                        self._out.pop(key).close()
                    except OSError:
                        pass
            for key in wanted:
                if key in self._out:
                    continue
                try:
                    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW,
                                      socket.htons(3))
                    s.bind((self.ports[key]["stub"], 0))
                    # 内核会把 VLAN 标签从帧里摘掉塞进 auxdata，
                    # 打开 PACKET_AUXDATA 才能在 recvmsg 里把标签补回来
                    try:
                        s.setsockopt(263, 8, 1)      # SOL_PACKET, PACKET_AUXDATA
                    except OSError:
                        pass
                    s.setblocking(False)
                    self._out[key] = s
                except OSError:
                    pass
            self._socks = {s: k for k, s in self._out.items()
                           if not self.ports.get(k, {}).get("mirror")}

    def _rebuild(self):
        keys = {k for k, p in self.ports.items()
                if p["vlans"] and p["up"] and not p["mirror"]}
        allv = set()
        for k in keys:
            allv |= self.ports[k]["vlans"]
        allv.add(1)
        self._groups, self._members = {}, {}
        self._mirrors = {}
        for k, p in self.ports.items():
            if p["mirror"]:
                for a, b in self.links:
                    if a == k:
                        self._mirrors[b] = k
                    elif b == k:
                        self._mirrors[a] = k
        for v in allv:
            parent = {k: k for k in keys if v in self.ports[k]["vlans"]}

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            def union(a, b):
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra

            # 同一台桥设备（交换机/云/AP）内部：VLAN 内全通。
            # 路由器/PC 不是桥，它们自己的两个口不能被并到一起。
            bridges = {}
            for k in parent:
                d = self.ports[k]["dev"]
                if d and self.ports[k]["bridge"]:
                    bridges.setdefault(d, []).append(k)
            for d, ks in bridges.items():
                for k in ks[1:]:
                    union(ks[0], k)
            # 链路两端都允许该 VLAN 才通
            for a, b in self.links:
                if a in parent and b in parent:
                    union(a, b)
            groups = {}
            for k in parent:
                groups.setdefault(find(k), []).append(k)
            self._groups[v] = {k: find(k) for k in parent}
            self._members[v] = {g: ks for g, ks in groups.items()}
        self._resolve_learn()

    def _resolve_learn(self):
        """算每个端口上的 MAC 应该记在哪台交换机的哪个口上。

        一帧从端点（PC/路由/三层口）进来后，路径上每台交换机都会学到它，
        记录的是「朝向这个端点的那条链路」的端口。这里按物理链路做 BFS，
        给每个端点算出每台交换机的这个端口。
        """
        adj = {}
        for a, b in self.links:
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
        # 同一台桥设备（交换机/云/AP）内部全通
        by_dev = {}
        for k, p in self.ports.items():
            if p.get("bridge") and not p["mirror"]:
                by_dev.setdefault(p["dev"], []).append(k)
        for ks in by_dev.values():
            for k in ks:
                adj.setdefault(k, set()).update(x for x in ks if x != k)

        self.learn = {}
        self.learn_all = {}
        self._learn_key = {}
        for start, sp in self.ports.items():
            if sp["mirror"]:
                continue
            if sp.get("bridge") and not sp.get("l3"):
                continue          # 只从端点开始算
            res = {}
            seen = {start}
            q = [start]
            while q:
                cur = q.pop(0)
                for nb in adj.get(cur, ()):
                    if nb in seen:
                        continue
                    seen.add(nb)
                    np_ = self.ports.get(nb)
                    if (np_ and np_["dev"] in self.switch_ids
                            and not np_["mirror"]
                            and np_["dev"] not in res):
                        res[np_["dev"]] = np_["port"]
                        if start not in self._learn_key:
                            self._learn_key[start] = nb
                    q.append(nb)
            if sp.get("l3") and sp["dev"] in self.switch_ids:
                res[sp["dev"]] = sp["port"]
            self.learn_all[start] = res
            first = next(iter(res.items()), None)
            if first:
                self.learn[start] = first

    # ---------- 运行时 ----------
    def start(self):
        self.build()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run,
                                        name=f"vlan-{self.name}", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        for s in list(self._out.values()):
            try:
                s.close()
            except OSError:
                pass
        self._out.clear()
        self._socks.clear()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def attach(self, stub, dev=None, port=None, vlans=None, pvid=1,
               tagged=False, mirror=False, mirror_of=None, bridge=False):
        key = f"tap:{stub}" if mirror else f"dev:{dev}:{port}:{stub}"
        self.add_port(key, dev=dev, port=port, stub=stub,
                      vlans=vlans or {1}, pvid=pvid, tagged=tagged,
                      tagged_vlans=vlans if tagged else [],
                      mirror=mirror, bridge=bridge)
        if mirror and mirror_of:
            self.add_link(key, mirror_of)
        self.build()
        return key

    def detach(self, stub):
        key = next((k for k, p in self.ports.items() if p["stub"] == stub), None)
        if not key:
            return
        s = self._out.pop(key, None)
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
        self._socks = {s: k for k, s in self._out.items()}
        self.ports.pop(key, None)
        self.links = [(a, b) for a, b in self.links if key not in (a, b)]
        self.build()

    def mac_table(self, vlan=None):
        now = time.time()
        self._age(now)
        out = []
        for (v, mac), (key, ts) in self.mac.items():
            if vlan is not None and v != vlan:
                continue
            p = self.ports.get(key) or {}
            places = self.learn_all.get(key) or {}
            if not places:
                dev, port = self.learn.get(key, (p.get("dev"), p.get("port")))
                places = {dev: port}
            if isinstance(mac, (bytes, bytearray)):
                mac = ":".join(f"{b:02x}" for b in mac)
            for dev, port in places.items():
                # 这台交换机的出端口必须允许这个 VLAN，否则这帧到不了它
                pk = f"{dev}:{port}"
                qp = self.ports.get(pk)
                if qp is not None and qp["vlans"] and v not in qp["vlans"]:
                    continue
                out.append({"vlan": v, "mac": mac, "dev": dev,
                            "port": port, "edge": p.get("dev")})
        return out

    def _age(self, now):
        for k, (key, ts) in list(self.mac.items()):
            if now - ts > 300:
                self.mac.pop(k, None)

    # 入方向：去/取 VLAN 标签
    @staticmethod
    def _vlan_from_aux(frame, anc):
        """把内核 offload 掉的 802.1Q 头补回来（veth 上默认会摘标签）。"""
        for level, typ, data in anc or ():
            if level == 263 and typ == 8 and len(data) >= 18:
                tci = int.from_bytes(data[16:18], "little")
                if tci & 0x0fff and frame[12:14] != b"\x81\x00":
                    # 只补 VLAN ID，优先级位不要（_vlan_of 会把 16 位当 VID）
                    vid = (tci & 0x0fff).to_bytes(2, "big")
                    return frame[:12] + b"\x81\x00" + vid + frame[12:]
        return frame

    @staticmethod
    def _vlan_of(frame):
        if len(frame) >= 18 and frame[12:14] == b"\x81\x00":
            return (frame[14] << 8) | frame[15], 18
        return None, 14

    @staticmethod
    def _strip(frame, off):
        """去掉 802.1Q 头：TPID+TCI 在 12..15，ethertype 在 16..17。"""
        return frame[:12] + frame[16:] if off == 18 else frame

    @staticmethod
    def _tag(frame, vlan):
        if frame[12:14] == b"\x81\x00":
            return frame[:14] + vlan.to_bytes(2, "big") + frame[16:]
        return frame[:12] + b"\x81\x00" + vlan.to_bytes(2, "big") + frame[12:]

    def _run(self):
        while not self._stop.is_set():
            # 三层口发出来的帧先注入
            with self._l3_lock:
                inj, self._queue = self._queue, []
            for item in inj:
                key, frame = item[0], item[1]
                vlan = item[2] if len(item) > 2 else None
                try:
                    self._handle(key, frame, injected=True, vlan_override=vlan)
                except Exception as e:
                    print(f"[vlan] 注入失败: {e}")
            socks = [s for k, s in self._out.items()
                     if not self.ports.get(k, {}).get("mirror")]
            if not socks:
                time.sleep(0.05)
                continue
            try:
                ready, _, _ = select.select(socks, [], [], 0.1)
            except (OSError, ValueError):
                break
            for src in ready:
                key = next((k for k, s in self._out.items() if s is src), None)
                if key is None:
                    continue
                try:
                    frame, anc, _fl, _ad = src.recvmsg(65535, 64)
                except OSError:
                    continue
                frame = self._vlan_from_aux(frame, anc)
                if len(frame) < 14:
                    continue
                self._handle(key, frame)

    def _handle(self, key, frame, injected=False, vlan_override=None):
        if _DEBUG_L3:
            print(f"[l3] handle self={id(self)} key={key} inj={injected}")
        now = time.time()
        p = self.ports.get(key)
        if not p or not p["up"]:
            return
        vlan, off = self._vlan_of(frame)
        if vlan is None:
            vlan = vlan_override or p["pvid"]
        elif vlan not in p["vlans"]:
            self.stats["drop"] += 1
            return
        if vlan not in p["vlans"] and vlan_override is None:
            return
        if vlan in (p.get("blocked") or ()):
            self.stats["drop"] += 1
            return
        # 三层口：帧到这里就交给交换机的 IP 栈，不再二层转发
        if p.get("l3") and not injected:
            self._l3_input(p, frame)
            return
        self.stats["in"] += 1
        src_mac = frame[6:12]
        mk = self._mirrors.get(self._learn_key.get(key))
        if mk and mk != key:
            ms = self._out.get(mk)
            if ms is not None:
                try:
                    ms.send(self._strip(frame, off))
                except OSError:
                    pass
        self.mac[(vlan, src_mac)] = (key, now)
        gmap = self._groups.get(vlan) or {}
        gid = gmap.get(key)
        if gid is None:
            return
        members = self._members.get(vlan, {}).get(gid) or []
        body = self._strip(frame, off)
        # Vlanif 网关：这一帧会经过该 VLAN 里的每台交换机，谁有网关谁处理
        if True:
            seen = set()
            for k in members:
                q = self.ports.get(k) or {}
                d = q.get("dev")
                if d in seen:
                    continue
                seen.add(d)
                sw = self.vifs.get(d)
                if sw and vlan in sw and self._vif_input(q, vlan, body):
                    return
        dst = frame[0:6]
        is_bcast = dst[:3] == b"\xff\xff\xff" or dst[0] & 1
        target = None
        if not is_bcast:
            hit = self.mac.get((vlan, dst))
            if hit and hit[0] in members and hit[0] != key:
                target = hit[0]
        if target:
            dests = [target]
        else:
            dests = [k for k in members if k != key]
            self.stats["flood"] += 1
        for k in dests:
            q = self.ports.get(k)
            if not q or not q["vlans"]:
                continue
            if vlan not in q["vlans"]:
                continue
            if vlan in (q.get("blocked") or ()):
                continue
            if q.get("l3"):
                # 三层口没有网卡 socket，帧直接交给它的 IP 栈
                self._l3_input(q, body)
                continue
            sock = self._out.get(k)
            if sock is None:
                continue
            tag = (vlan in (q.get("tagged_vlans") or set())
                   or (q.get("tagged") and not q.get("tagged_vlans")))
            out = self._tag(body, vlan) if tag else body
            try:
                sock.send(out)
                self.stats["out"] += 1
            except OSError:
                pass
            mk = self._mirrors.get(self._learn_key.get(k))
            if mk and mk != k:
                ms = self._out.get(mk)
                if ms is not None:
                    try:
                        ms.send(body)
                    except OSError:
                        pass

    # ---------- 三层口（undo portswitch）----------
    def _l3_send(self, key, frame, vlan=None):
        with self._l3_lock:
            self._queue.append((key, frame, vlan))
        if _DEBUG_L3:
            print(f"[l3] send self={id(self)} key={key} len={len(frame)}")

    def _l3_input(self, p, frame):
        l3 = p.get("l3") or {}
        my_ip = l3.get("ip")
        my_mac = _mac_bytes(l3.get("mac") or "")
        if not my_ip or len(my_mac) != 6:
            return
        eth = frame[12:14]
        if eth == b"\x08\x06" and len(frame) >= 42:
            self._l3_arp(p, frame, my_ip, my_mac)
        elif eth == b"\x08\x00":
            self._l3_ip(p, frame, my_ip, my_mac)

    # ---------- Vlanif 网关（交换机内部三层转发）----------
    def _vif_send(self, key, frame, vlan):
        self._l3_send(key, frame, vlan)

    def _vif_key(self, dev, vid):
        """该交换机上允许这个 VLAN 的端口，注入帧要用它做入口。"""
        for k, q in self.ports.items():
            if q.get("dev") == dev and vid in (q.get("vlans") or ()):
                return k
        return None

    def _vif_input(self, p, vlan, frame):
        """返回 True 表示这帧被网关吃掉了（回 ARP、回 ping 或路由走）。"""
        dev = p["dev"]
        my_macs = [_mac_bytes(v.get("mac") or "")
                   for v in (self.vifs.get(dev) or {}).values()]
        if frame[6:12] in my_macs:
            return False          # 自己刚转发出去的包，不要再路由一遍
        sw = self.vifs.get(dev) or {}
        vif = sw.get(vlan)
        if _DEBUG_L3:
            print(f"[vif] dev={dev} vlan={vlan} has={bool(vif)} all={list(sw)}",
                  flush=True)
        if not vif:
            return False
        my_mac = _mac_bytes(vif["mac"])
        eth = frame[12:14]
        if eth == b"\x08\x06" and len(frame) >= 42:
            op = int.from_bytes(frame[20:22], "big")
            sha = frame[22:28]
            spa = socket.inet_ntoa(frame[28:32])
            tpa = socket.inet_ntoa(frame[38:42])
            if op in (1, 2):
                vif["arp"][spa] = {"mac": ":".join(f"{b:02x}" for b in sha),
                                   "ts": time.time()}
            if _DEBUG_L3 and tpa == vif["ip"]:
                print(f"[vif] arp op={op} {spa}->{tpa}")
            if op == 1 and tpa == vif["ip"]:
                payload = (struct.pack("!HHBBH", 1, 0x0800, 6, 4, 2) + my_mac +
                           socket.inet_aton(vif["ip"]) + sha +
                           socket.inet_aton(spa))
                rep = (sha + my_mac + b"\x08\x06" + payload).ljust(60, b"\x00")
                self._vif_send(self._key_of(p), rep, vlan)
                return True
            return op == 2 and tpa == vif["ip"]
        if eth != b"\x08\x00":
            return False
        ihl = (frame[14] & 0x0f) * 4
        if ihl < 20 or len(frame) < 14 + ihl + 8:
            return False
        total = int.from_bytes(frame[16:18], "big")
        pkt = bytearray(frame[14:14 + (total or len(frame) - 14)])
        if len(pkt) < ihl + 8 or pkt[9] != 1:
            return False
        dst_ip = socket.inet_ntoa(bytes(pkt[16:20]))
        src_ip = socket.inet_ntoa(bytes(pkt[12:16]))
        # 发给网关自己的 ping
        if dst_ip == vif["ip"]:
            if pkt[ihl] == 0:
                # 自己发出的 ping 的回包：登记，让 CLI 的 ping 能等到
                ident = int.from_bytes(pkt[ihl + 4:ihl + 6], "big")
                seq = int.from_bytes(pkt[ihl + 6:ihl + 8], "big")
                self._icmp_wait[(dev, src_ip, ident, seq)] = time.time()
                return True
            if pkt[ihl] != 8:
                return True
            icmp_off = ihl
            pkt[icmp_off] = 0
            pkt[icmp_off + 2:icmp_off + 4] = b"\x00\x00"
            pkt[12:16], pkt[16:20] = pkt[16:20], pkt[12:16]
            pkt[8] = 255
            pkt[10:12] = b"\x00\x00"
            pkt[10:12] = _csum(bytes(pkt[:ihl])).to_bytes(2, "big")
            pkt[icmp_off + 2:icmp_off + 4] = _csum(bytes(pkt[icmp_off:])).to_bytes(2, "big")
            out = frame[6:12] + my_mac + b"\x08\x00" + bytes(pkt)
            self._vif_send(self._key_of(p), out, vlan)
            return True
        # 本机别的接口 / 环回地址：自己应答
        if dst_ip in (self.locals.get(dev) or ()) and dst_ip != vif["ip"]:
            if pkt[ihl] == 8:
                body = bytearray(pkt)
                body[12:16], body[16:20] = pkt[16:20], pkt[12:16]
                body[ihl] = 0
                body[ihl + 2:ihl + 4] = b"\x00\x00"   # 先把 ICMP 校验和清零
                body[8] = 255
                body[10:12] = b"\x00\x00"
                body[10:12] = _csum(bytes(body[:ihl])).to_bytes(2, "big")
                body[ihl + 2:ihl + 4] = _csum(bytes(body[ihl:])).to_bytes(2, "big")
                out = frame[6:12] + my_mac + b"\x08\x00" + bytes(body)
                self._vif_send(self._key_of(p), out, vlan)
            return True
        # 不是给网关的：先看直连，再查路由表做三层转发
        nexthop, out_vif = dst_ip, None
        for vid, cand in sw.items():
            if vid == vlan:
                continue
            try:
                net = ipaddress.IPv4Network(
                    f'{cand["ip"]}/{_mask_len(cand["mask"])}', strict=False)
            except ValueError:
                continue
            if ipaddress.IPv4Address(dst_ip) in net:
                out_vif = cand
                break
        if out_vif is None:
            # 查路由表：下一跳要能落在某个直连网段里
            best = None
            for r in (self.routes.get(dev) or []):
                try:
                    rn = ipaddress.IPv4Network(
                        f'{r["net"]}/{r["mask"]}', strict=False)
                except (ValueError, KeyError):
                    continue
                if ipaddress.IPv4Address(dst_ip) in rn and (
                        best is None or rn.prefixlen > best[0]):
                    best = (rn.prefixlen, r["gw"] or dst_ip)
            if best is None:
                return False
            nexthop = best[1]
            for vid, cand in sw.items():
                if vid == vlan:
                    continue
                try:
                    net = ipaddress.IPv4Network(
                        f'{cand["ip"]}/{_mask_len(cand["mask"])}', strict=False)
                except ValueError:
                    continue
                if ipaddress.IPv4Address(nexthop) in net:
                    out_vif = cand
                    break
        if out_vif is None:
            return False
        vid = next((v for v, c in sw.items() if c is out_vif), vlan)
        if True:
            if ipaddress.IPv4Address(dst_ip) in ipaddress.IPv4Network(
                    f'{out_vif["ip"]}/{_mask_len(out_vif["mask"])}', strict=False):
                nexthop = dst_ip
            ent = out_vif["arp"].get(nexthop)
            if _DEBUG_L3:
                print(f"[vif] route {dst_ip} vlan {vlan}->{vid} arp={bool(ent)}",
                      flush=True)
            out_key = self._vif_key(dev, vid) or self._key_of(p)
            if not ent:
                # 先 ARP，包丢掉（和真机一样，解析完下一包才通）
                req = _arp_request(_mac_bytes(out_vif["mac"]),
                                   out_vif["ip"], nexthop)
                self._vif_send(out_key, req, vid)
                return True
            body = bytearray(pkt)
            body[8] = max(1, body[8] - 1)
            body[10:12] = b"\x00\x00"
            body[10:12] = _csum(bytes(body[:ihl])).to_bytes(2, "big")
            out = (_mac_bytes(ent["mac"]) + _mac_bytes(out_vif["mac"]) +
                   b"\x08\x00" + bytes(body))
            self._vif_send(out_key, out, vid)
            return True
        return False

    def _l3_arp(self, p, frame, my_ip, my_mac):
        op = int.from_bytes(frame[20:22], "big")
        sha, spa = frame[22:28], socket.inet_ntoa(frame[28:32])
        tha, tpa = frame[32:38], socket.inet_ntoa(frame[38:42])
        tbl = (p.get("l3") or {}).get("arp")
        if _DEBUG_L3:
            print(f"[l3] arp op={op} {spa}->{tpa} my={my_ip}")
        if op in (1, 2) and tbl is not None:
            tbl[spa] = {
                "mac": ":".join(f"{b:02x}" for b in sha),
                "port": p["port"], "ts": time.time(),
            }
        if op != 1 or tpa != my_ip:
            return
        payload = (struct.pack("!HHBBH", 1, 0x0800, 6, 4, 2) + my_mac +
                   socket.inet_aton(my_ip) + sha + socket.inet_aton(spa))
        reply = sha + my_mac + b"\x08\x06" + payload
        reply = reply.ljust(60, b"\x00")
        self._l3_send(self._key_of(p), reply)

    def _l3_ip(self, p, frame, my_ip, my_mac):
        ihl = (frame[14] & 0x0f) * 4
        if ihl < 20 or len(frame) < 14 + ihl + 8:
            return
        total = int.from_bytes(frame[16:18], "big")
        pkt = frame[14:14 + (total or len(frame) - 14)]
        if len(pkt) < ihl + 8 or pkt[9] != 1:
            return
        src, dst = pkt[12:16], pkt[16:20]
        if socket.inet_ntoa(dst) != my_ip:
            return
        icmp = pkt[ihl:]
        kind = icmp[0]
        if _DEBUG_L3:
            print(f"[l3] ip {socket.inet_ntoa(src)}->{socket.inet_ntoa(dst)}"
                  f" type={kind} seq={int.from_bytes(icmp[6:8],'big')}")
        if kind == 8:
            body = bytearray(pkt)
            body[ihl] = 0
            body[ihl + 2:ihl + 4] = b"\x00\x00"
            body[12:16], body[16:20] = pkt[16:20], pkt[12:16]
            body[8] = 255
            body[10:12] = b"\x00\x00"
            body[10:12] = _csum(bytes(body[:ihl])).to_bytes(2, "big")
            body[ihl + 2:ihl + 4] = _csum(bytes(body[ihl:])).to_bytes(2, "big")
            out = frame[6:12] + my_mac + b"\x08\x00" + bytes(body)
            self._l3_send(self._key_of(p), out)
        elif kind == 0:
            ident = int.from_bytes(icmp[4:6], "big")
            seq = int.from_bytes(icmp[6:8], "big")
            self._icmp_wait[(p["dev"], socket.inet_ntoa(src), ident, seq)] = \
                time.time()

    def _key_of(self, p):
        for k, q in self.ports.items():
            if q is p:
                return k
        return f'dev:{p["dev"]}:{p["port"]}:None'

    def l3_state(self, dev):
        out = []
        for k, p in self.ports.items():
            if p["dev"] == dev and p.get("l3"):
                out.append((k, p, p["l3"]))
        return out

    def vif_route(self, dev, ip):
        """Vlanif 视角查路由：返回 (vid, vif, 下一跳)。"""
        sw = self.vifs.get(dev) or {}
        try:
            dst = ipaddress.IPv4Address(ip)
        except ValueError:
            return None
        for vid, v in sw.items():
            try:
                net = ipaddress.IPv4Network(
                    f'{v["ip"]}/{_mask_len(v["mask"])}', strict=False)
            except ValueError:
                continue
            if dst in net and dst != ipaddress.IPv4Address(v["ip"]):
                return (vid, v, str(dst))
        best = None
        for r in (self.routes.get(dev) or []):
            try:
                rn = ipaddress.IPv4Network(f'{r["net"]}/{r["mask"]}',
                                           strict=False)
            except (ValueError, KeyError):
                continue
            if dst in rn and (best is None or rn.prefixlen > best[0]):
                best = (rn.prefixlen, r["gw"] or str(dst))
        if best is None:
            return None
        hop = best[1]
        for vid, v in sw.items():
            try:
                net = ipaddress.IPv4Network(
                    f'{v["ip"]}/{_mask_len(v["mask"])}', strict=False)
            except ValueError:
                continue
            if ipaddress.IPv4Address(hop) in net:
                return (vid, v, hop)
        return None

    def vif_ping(self, dev, ip, count=5, timeout=1.0):
        """从 Vlanif 发 ping（交换机/AC 的 ping 命令用）。"""
        hit = self.vif_route(dev, ip)
        if not hit:
            return None
        vid, v, hop = hit
        key = self._vif_key(dev, vid)
        if key is None:
            return None
        my_mac = _mac_bytes(v["mac"])
        my_ip = v["ip"]
        # 先解析下一跳/目的 MAC
        ent = v["arp"].get(hop)
        if not ent or time.time() - ent.get("ts", 0) > 120:
            self._vif_send(key, _arp_request(my_mac, my_ip, hop), vid)
            end = time.time() + 1.0
            while time.time() < end:
                ent = v["arp"].get(hop)
                if ent:
                    break
                time.sleep(0.02)
        if not ent:
            return [f"  Request time out"] * count + [
                f"  --- {ip} ping statistics ---",
                f"  {count} packet(s) transmitted",
                "  0 packet(s) received",
                "  100.00% packet loss"]
        dst_mac = _mac_bytes(ent["mac"])
        ident = random.randint(1, 0x7fff)
        ok, rtts, out = 0, [], []
        for seq in range(1, count + 1):
            self._vif_send(key, _icmp_echo(my_mac, dst_mac, my_ip, ip,
                                           ident, seq, 56), vid)
            end = time.time() + timeout
            hit2 = False
            while time.time() < end:
                if (dev, ip, ident, seq) in self._icmp_wait:
                    hit2 = True
                    break
                time.sleep(0.02)
            if hit2:
                ok += 1
                rtts.append(1)
                out.append(f"  Reply from {ip}: bytes=56 Sequence={seq} "
                           f"ttl=255 time=1 ms")
            else:
                out.append("  Request time out")
        out += [f"  --- {ip} ping statistics ---",
                f"  {count} packet(s) transmitted",
                f"  {ok} packet(s) received",
                f"  {100.0 * (count - ok) / count:.2f}% packet loss"]
        if rtts:
            out.append("  round-trip min/avg/max = 1/1/1 ms")
        return out

    def l3_ping(self, dev, port, ip, count=5, timeout=1.0, gw_ip=None):
        """三层口 ping：先 ARP，再发 ICMP，返回 VRP 风格的输出行。"""
        key = None
        l3 = None
        for k, p, info in self.l3_state(dev):
            if p["port"] == port:
                key, l3 = k, info
                break
        if l3 is None:
            return None
        my_mac = _mac_bytes(l3.get("mac") or "")
        my_ip = l3.get("ip")
        tbl = l3.setdefault("arp", {})
        out = [f"  PING {ip}: 56  data bytes, press CTRL_C to break"]
        # 先解析 ARP（跨网段时解析的是网关）
        need = gw_ip or ip
        ent = tbl.get(need)
        if not ent or time.time() - ent["ts"] > 120:
            self._l3_send(key, _arp_request(my_mac, my_ip, need))
            end = time.time() + 1.0
            while time.time() < end:
                ent = tbl.get(need)
                if ent:
                    break
                time.sleep(0.02)
        if not ent:
            for i in range(1, count + 1):
                out.append("  Request time out")
            out += [f"  --- {ip} ping statistics ---",
                    f"  {count} packet(s) transmitted",
                    "  0 packet(s) received",
                    "  100.00% packet loss"]
            return out
        dst_mac = _mac_bytes(ent["mac"])
        ident = random.randint(1, 0x7fff)
        ok, rtts = 0, []
        for seq in range(1, count + 1):
            frame = _icmp_echo(my_mac, dst_mac, my_ip, ip, ident, seq, 56)
            self._l3_send(key, frame)
            end = time.time() + timeout
            hit = False
            while time.time() < end:
                if (dev, ip, ident, seq) in self._icmp_wait:
                    hit = True
                    break
                time.sleep(0.02)
            if hit:
                ok += 1
                rtts.append(1)
                out.append(f"  Reply from {ip}: bytes=56 Sequence={seq} "
                           f"ttl=255 time=1 ms")
            else:
                out.append("  Request time out")
        out += [f"  --- {ip} ping statistics ---",
                f"  {count} packet(s) transmitted",
                f"  {ok} packet(s) received",
                f"  {100.0 * (count - ok) / count:.2f}% packet loss"]
        if rtts:
            out.append("  round-trip min/avg/max = 1/1/1 ms")
        return out

    def arp_rows(self, dev):
        rows = []
        for (d, ip), v in list(self.arp.items()):
            if d != dev:
                continue
            if time.time() - v["ts"] > 1200:
                self.arp.pop((d, ip), None)
                continue
            rows.append({"ip": ip, "mac": v["mac"], "port": v["port"],
                         "age": int(time.time() - v["ts"])})
        rows.sort(key=lambda r: ipaddress.IPv4Address(r["ip"]))
        return rows


# ---------------------------------------------------------------------------
# VRP 子集
# ---------------------------------------------------------------------------


def _handler_errors(fn):
    """显式 handler 的统一异常兜底：维持原命令实现的错误输出格式。"""
    @functools.wraps(fn)
    def wrapper(self, node, tokens):
        try:
            return fn(self, node, tokens)
        except Exception as exc:
            self._p(f"Error: {exc}")
    return wrapper

class SwitchCLI(TreeMixin, SvcMixin):
    """ENSP-LSW 风格的行模式命令行。

    手写实现保留：sysname / vlan / interface / port link-type /
    port default vlan / port trunk allow-pass / shutdown /
    display vlan|interface brief|mac-address|current-configuration / save。

    命令树（TreeMixin）只做两件事：`?` 列完整命令清单（按视图）、
    手写引擎不认识的命令交给树（有 cmd_xxx 就执行，没有就说明未模拟）。
    """

    TREE_VIEWS = {
        "user": "user",
        "system": "system",
        "iface": "interface",
        "vlanif": "interface",
        "mgmt": "interface",
        "loopback": "interface",
        "vlan": "vlan",
        "ospf": "ospf",
        "ospf-area": "ospf",
    }

    def __init__(self, cfg: SwitchConfig, if_name, on_change=None,
                 link_state=None, mac_table=None, history=None,
                 ping_cb=None, arp_rows=None, stp_info=None):
        self.cfg = cfg
        self.if_name = if_name
        self.on_change = on_change
        self.link_state = link_state or (lambda i: True)
        self.mac_table = mac_table or (lambda vlan=None: [])
        self.ping_cb = ping_cb
        self.arp_rows = arp_rows or (lambda: [])
        self.stp_info = stp_info
        self.set_view("user")
        self.ifports = []
        self.range_mode = False
        self.vlan = None
        self.out = []
        self.editor = LineEditor(self.prompt, self.execute, self.help,
                                 self.complete, self.out, history)
        self.svc_init()

    def attach_tree(self, model: str) -> None:
        super().attach_tree(model)
        from . import ops_switch
        if getattr(self, "handlers", None) is not None:
            ops_switch.install(self)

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
        name = self.cfg.sysname or "HUAWEI"
        if view == "user":
            return f"<{name}>"
        if view == "iface":
            if getattr(self, "range_mode", False):
                return f"[{name}-port-group]"
            ports = getattr(self, "ifports", None) or []
            if not ports:
                return f"[{name}]"
            one = self.if_name(ports[0])
            return f"[{name}-{self._long(one)}]"
        if view == "vlanif":
            vid = getattr(self, "vlan_id", 0)
            if not vid:
                return f"[{name}]"
            return f"[{name}-Vlanif{vid}]"
        if view == "mgmt":
            return f"[{name}-MEth0/0/0]"
        if view == "vlan":
            vid = getattr(self, "vlan", 0)
            if not vid:
                return f"[{name}]"
            return f"[{name}-vlan{vid}]"
        if view == "loopback":
            return f"[{name}-LoopBack0]"
        if view == "ospf":
            return f"[{name}-ospf-{self.cfg.ospf.get('pid', 1)}]"
        if view == "ospf-area":
            return (f"[{name}-ospf-{self.cfg.ospf.get('pid', 1)}"
                    f"-area-{getattr(self, 'area', '0.0.0.0')}]")
        return f"[{name}]"

    @staticmethod
    def _long(short):
        """GE1/0/1 → GigabitEthernet1/0/1"""
        return short.replace("GE", "GigabitEthernet", 1) \
            if short.startswith("GE") else short

    def _p(self, text=""):
        self.out.append(text + "\r\n")

    # ---------- 输入 ----------
    def feed(self, data: str) -> str:
        return self.editor.feed(data)

    # ---------- 命令 ----------
    def execute(self, line):
        line = line.strip()
        if not line:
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
        # 从接口类子视图直接敲 interface 时先回系统视图（真机行为）
        if self.view in ("iface", "vlanif", "mgmt", "loopback", "vlan") and \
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
        self._p("Error: Unrecognized command found at '^' position.")

    # ---------- 命令树 handler：逐条命令显式实现 ----------
    TREE_ALIASES = {"system-view": "cmd_system_view",
                    "router-id": "cmd_router_id"}

    @_handler_errors
    def cmd_system_view(self, node, tokens):
        view = self.view
        if view == "user":
            self.set_view("system")
            self._p("Enter system view, return user view with Ctrl+Z.")
        elif view in ("system", "iface", "vlanif", "mgmt", "vlan",
                      "loopback", "ospf", "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_display(self, node, tokens):
        view = self.view
        if view in ("user", "system", "vlan"):
            self._display(tokens[1:])
            return
        if view == "iface":
            sub = self._match(tokens[1].lower() if len(tokens) > 1 else "",
                              ("this", "current-configuration"))
            if sub in ("this", "current-configuration"):
                for i in self.ifports:
                    self._p(f"interface {self._long(self.if_name(i))}")
                    for ln in self._if_lines(i):
                        self._p(" " + ln)
                    self._p("#")
            else:
                self._display(tokens[1:])
            return
        if view == "vlanif":
            v = self.cfg.vlanifs.setdefault(
                self.vlan_id, _default_vlanif())
            sub = self._match(tokens[1].lower() if len(tokens) > 1 else "",
                              ("this", "current-configuration"))
            if not sub:
                self._display(tokens[1:])
                return
            self._p(f"interface Vlanif{self.vlan_id}")
            if v["ip"]:
                self._p(f" ip address {v['ip']} {v['mask']}")
            if v.get("dhcp"):
                self._p(f" dhcp select {v['dhcp']}")
            if v.get("relay"):
                self._p(f" dhcp relay server-ip {v['relay']}")
            for g in (v.get("gw_list") or []):
                self._p(f" dhcp server gateway-list {g}")
            if v.get("option43"):
                self._p(" dhcp server option 43 sub-option 2 ip-address "
                        + v["option43"])
            if v.get("client"):
                self._p(" ip address dhcp-alloc")
            if v["shutdown"]:
                self._p(" shutdown")
            self._p("#")
            return
        if view == "mgmt":
            m = self.cfg.mgmt
            sub = self._match(tokens[1].lower() if len(tokens) > 1 else "",
                              ("this", "current-configuration"))
            if not sub:
                self._display(tokens[1:])
            else:
                self._p("interface MEth0/0/0")
                if m["ip"]:
                    self._p(f" ip address {m['ip']} {m['mask']}")
                if m["shutdown"]:
                    self._p(" shutdown")
                self._p("#")
            return
        if view == "loopback":
            lb = self.cfg.loopback
            sub = self._match(tokens[1].lower() if len(tokens) > 1 else "",
                              ("this", "current-configuration"))
            if not sub:
                self._display(tokens[1:])
            else:
                self._p("interface LoopBack0")
                if lb.get("ip"):
                    self._p(f' ip address {lb["ip"]} {lb.get("mask")}')
                self._p("#")
            return
        if view == "ospf":
            ospf = self.cfg.ospf or {"pid": 1, "areas": {}}
            self._p(f'ospf {ospf.get("pid", 1)} router-id '
                    f'{ospf.get("router_id", "")}')
            for area, nets in (ospf.get("areas") or {}).items():
                self._p(f" area {area}")
                for n in nets:
                    self._p(f'  network {n["net"]} {n["wild"]}')
            self._p("#")
            return
        if view == "ospf-area":
            ospf = self.cfg.ospf or {"pid": 1, "areas": {}}
            for n in (ospf.get("areas", {}).get(
                    getattr(self, "area", "0.0.0.0"), []) or []):
                self._p(f' network {n["net"]} {n["wild"]}')

    def cmd_display_this(self, node, tokens):
        self._show_this()

    def cmd_display_current_configuration(self, node, tokens):
        self._display(["current-configuration"])

    def _show_this(self):
        """display this：按当前视图输出本视图配置（M8 直接 handler）。"""
        v = self.view
        if v == "iface":
            for i in self.ifports:
                self._p(f"interface {self._long(self.if_name(i))}")
                for ln in self._if_lines(i):
                    self._p(" " + ln)
                self._p("#")
        elif v == "vlanif":
            vid = getattr(self, "vlan_id", 0)
            vv = self.cfg.vlanifs.get(vid) or {}
            self._p(f"interface Vlanif{vid}")
            if vv.get("ip"):
                self._p(f" ip address {vv['ip']} {vv['mask']}")
            if vv.get("dhcp"):
                self._p(f" dhcp select {vv['dhcp']}")
            if vv.get("relay"):
                self._p(f" dhcp relay server-ip {vv['relay']}")
            for g in (vv.get("gw_list") or []):
                self._p(f" dhcp server gateway-list {g}")
            if vv.get("option43"):
                self._p(" dhcp server option 43 sub-option 2 ip-address "
                        + vv["option43"])
            if vv.get("client"):
                self._p(" ip address dhcp-alloc")
            if vv.get("shutdown"):
                self._p(" shutdown")
            self._p("#")
        elif v == "mgmt":
            m = self.cfg.mgmt
            self._p("interface MEth0/0/0")
            if m.get("ip"):
                self._p(f" ip address {m['ip']} {m['mask']}")
            if m.get("shutdown"):
                self._p(" shutdown")
            self._p("#")
        elif v == "loopback":
            lb = self.cfg.loopback
            self._p("interface LoopBack0")
            if lb.get("ip"):
                self._p(f' ip address {lb["ip"]} {lb.get("mask")}')
            self._p("#")
        elif v == "ospf":
            ospf = self.cfg.ospf or {}
            self._p(f'ospf {ospf.get("pid", 1)} router-id '
                    f'{ospf.get("router_id", "")}')
            for area, nets in (ospf.get("areas") or {}).items():
                self._p(f" area {area}")
                for n in nets:
                    self._p(f'  network {n["net"]} {n["wild"]}')
            self._p("#")
        elif v == "ospf-area":
            ospf = self.cfg.ospf or {}
            for n in (ospf.get("areas", {}).get(
                    getattr(self, "area", "0.0.0.0"), []) or []):
                self._p(f' network {n["net"]} {n["wild"]}')
        else:
            self._display(["this"])

    @_handler_errors
    def cmd_save(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view in ("user", "system", "iface", "vlanif", "mgmt"):
            self.cfg.save()
            self._p("The current configuration is saved successfully.")
        elif view in ("loopback", "ospf"):
            self.cfg.save()
            self._p("The current configuration has been saved.")
        elif view in ("vlan", "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    def cmd_quit(self, node, tokens):
        if self.view == "user":
            self._p("  Configuration console exit.")
        else:
            self.quit_view()

    @_handler_errors
    def cmd_ping(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view in ("user", "system", "iface"):
            self._ping(tokens[1:])
        elif view in ("vlanif", "mgmt", "vlan", "loopback", "ospf",
                      "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_reset(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view in ("user", "system"):
            self._reset(tokens[1:])
        elif view in ("iface", "vlanif", "mgmt", "vlan", "loopback", "ospf",
                      "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_sysname(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view == "system":
            if len(tokens) < 2:
                self._p("Error: Incomplete command found at '^' position.")
                return
            self.cfg.sysname = tokens[1]
            self.cfg.save()
            self._changed()
        elif view in ("user", "iface", "vlanif", "mgmt", "vlan", "loopback",
                      "ospf", "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_vlan(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view != "system":
            if view in ("user", "iface", "vlanif", "mgmt", "vlan",
                        "loopback", "ospf", "ospf-area"):
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if len(tokens) > 1 and \
                self._match(tokens[1].lower(), ("batch",)) == "batch":
            vs = self._parse_vlans(tokens[2:])
            if not vs:
                self._p("Error: Incomplete command found at '^' position.")
                return
            self.cfg.vlans |= set(vs)
            self.cfg.save()
            self._changed()
        else:
            try:
                v = int(tokens[1])
                if 1 <= v <= 4094:
                    self.cfg.vlans.add(v)
                    self.cfg.save()
                    self.vlan = v
                    self.set_view("vlan")
                    self._changed()
                else:
                    self._p("Error: VLAN ID 超出范围。")
            except (IndexError, ValueError):
                self._p("Error: Incomplete command found at '^' position.")

    @_handler_errors
    def cmd_undo(self, node, tokens):
        view = self.view
        if view == "vlanif":
            v = self.cfg.vlanifs.setdefault(
                self.vlan_id, _default_vlanif())
        if view == "system":
            if len(tokens) >= 3 and tokens[1].lower() == "dhcp":
                self.cfg.dhcp = False
                for item in self.cfg.vlanifs.values():
                    item["dhcp"] = ""
                self._done()
            elif len(tokens) >= 2 and \
                    self._match(tokens[1].lower(), ("stp",)) == "stp":
                sub = tokens[2].lower() if len(tokens) > 2 else ""
                if sub.startswith("en"):
                    self.cfg.stp_enabled = True
                elif sub.startswith("ro"):
                    self.cfg.stp_root = ""
                elif sub.startswith("pr"):
                    self.cfg.stp_priority = 32768
                else:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                self._done()
            elif len(tokens) >= 2 and \
                    self._match(tokens[1].lower(), ("vlan",)) == "vlan":
                vs = self._parse_vlans(tokens[2:])
                for vid in vs:
                    if vid == 1:
                        continue
                    self.cfg.vlans.discard(vid)
                    for p in self.cfg.ports.values():
                        if p["pvid"] == vid:
                            p["pvid"] = 1
                        if vid in p["trunk"]:
                            p["trunk"].remove(vid)
                self.cfg.save()
                self._changed()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view == "iface":
            t1 = tokens[1].lower() if len(tokens) > 1 else ""
            sub = self._match(t1, ("shutdown", "port", "portswitch", "ip",
                                   "port-isolate"))
            if sub == "shutdown":
                for i in self.ifports:
                    self.cfg.ports[i]["shutdown"] = False
                self._done()
            elif sub == "portswitch":
                for i in self.ifports:
                    p = self.cfg.ports[i]
                    p["portswitch"] = False
                    p["ip"] = p["mask"] = ""
                self._done()
            elif sub == "ip":
                for i in self.ifports:
                    p = self.cfg.ports[i]
                    p["ip"] = p["mask"] = ""
                self._done()
            elif tokens[1].lower() == "stp":
                what = tokens[2].lower() if len(tokens) > 2 else ""
                if what.startswith("co"):
                    for i in self.ifports:
                        self.cfg.ports[i]["stp_cost"] = 0
                elif what.startswith("ed"):
                    for i in self.ifports:
                        self.cfg.ports[i]["stp_edged"] = False
                else:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                self._done()
            elif sub == "port-isolate":
                if len(tokens) < 3 or self._match(
                        tokens[2].lower(), ("enable",)) != "enable":
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                for i in self.ifports:
                    self.cfg.ports[i]["isolate"] = False
                self._done()
            elif sub == "port":
                what = self._match(tokens[2].lower() if len(tokens) > 2
                                   else "", ("default", "trunk", "hybrid")) or ""
                if what == "trunk" and len(tokens) > 3 and \
                        self._match(tokens[3].lower(),
                                    ("allow-pass",)) == "allow-pass":
                    vs = set(self._parse_vlans(tokens[5:]))
                    for i in self.ifports:
                        p = self.cfg.ports[i]
                        p["trunk"] = [vid for vid in p["trunk"]
                                      if vid not in vs]
                    self._done()
                    return
                if what == "hybrid" and len(tokens) > 4:
                    kind = self._match(tokens[3].lower(),
                                       ("tagged", "untagged"))
                    if not kind:
                        self._p("Error: Unrecognized command found at '^' position.")
                        return
                    vs = set(self._parse_vlans(tokens[5:]))
                    for i in self.ifports:
                        p = self.cfg.ports[i]
                        p[kind] = [vid for vid in p[kind] if vid not in vs]
                    self._done()
                    return
                for i in self.ifports:
                    p = self.cfg.ports[i]
                    if what == "default":
                        p["pvid"] = 1
                    elif what == "trunk":
                        p["trunk"] = [1]
                        p["trunk_all"] = False
                    elif what == "hybrid":
                        p["tagged"], p["untagged"] = [], [1]
                        p["pvid"] = 1
                self._done()
            else:
                self._p("Error: Incomplete command found at '^' position.")
            return
        if view == "vlanif":
            if len(tokens) >= 2 and tokens[1].lower() == "ip":
                v["ip"] = v["mask"] = ""
                self._done()
            elif len(tokens) >= 2 and tokens[1].lower() == "dhcp":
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
                    v["dhcp"], v["relay"], v["gw_list"] = "", "", []
                    v["option43"] = ""
                self._done()
            elif len(tokens) >= 2 and tokens[1].lower() == "shutdown":
                v["shutdown"] = False
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view == "mgmt":
            m = self.cfg.mgmt
            if len(tokens) >= 2 and tokens[1].lower() == "ip":
                m["ip"] = m["mask"] = ""
                self._done()
            elif len(tokens) >= 2 and tokens[1].lower() == "shutdown":
                m["shutdown"] = False
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view in ("user", "vlan", "loopback", "ospf", "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_interface(self, node, tokens):
        if self.view in ("iface", "vlanif", "mgmt", "loopback", "vlan"):
            self.set_view("system")
        if self.view != "system":
            if self.view in ("user", "ospf", "ospf-area"):
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if len(tokens) > 1 and \
                (tokens[1].lower().startswith("meth")
                 or tokens[1].lower().startswith("m0/0/0")):
            self.set_view("mgmt")
        elif len(tokens) > 1 and tokens[1].lower().startswith("loopback"):
            self.set_view("loopback")
        elif len(tokens) > 1 and tokens[1].lower().startswith("vlanif"):
            tail = tokens[1][6:] if len(tokens[1]) > 6 else ""
            if not tail and len(tokens) > 2:
                tail = tokens[2]
            try:
                vid = int(tail)
            except ValueError:
                self._p("Error: Incomplete command found at '^' position.")
                return
            if not 1 <= vid <= 4094:
                self._p("Error: VLAN ID 超出范围。")
                return
            self.cfg.vlanifs.setdefault(vid, _default_vlanif())
            self.vlan_id = vid
            self.set_view("vlanif")
        else:
            args = tokens[1:]
            is_range = bool(args and args[0].lower() == "range")
            if is_range:
                args = args[1:]
            ports = self._parse_ifaces(args)
            if not ports:
                if args and not is_range:
                    self._p(f"Error: SEMANTIC_NOT_FOUND: interface "
                            f"'{args[0]}' does not exist.")
                else:
                    self._p("Error: Incomplete command found at '^' position.")
                return
            self.ifports = ports
            self.range_mode = len(ports) > 1 and bool(
                tokens[1:2] and tokens[1].lower() == "range")
            self.set_view("iface")

    def cmd_return(self, node, tokens):
        self.set_view("user")

    @_handler_errors
    def cmd_stp(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view == "system":
            self._stp(tokens[1:], False)
        elif view == "iface":
            self._stp(tokens[1:], True)
        elif view in ("user", "vlanif", "mgmt", "vlan", "loopback", "ospf",
                      "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ip(self, node, tokens):
        view = self.view
        if view == "vlanif":
            v = self.cfg.vlanifs.setdefault(
                self.vlan_id, _default_vlanif())
        if view == "system":
            if len(tokens) >= 2 and \
                    self._match(tokens[1].lower(), ("route-static",)):
                if len(tokens) < 5:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                net, mask, gw = tokens[2], tokens[3], tokens[4]
                if mask.isdigit():
                    mask = str(ipaddress.IPv4Network(
                        f"0.0.0.0/{mask}").netmask)
                self.cfg.routes = [r for r in self.cfg.routes
                                   if not (r["net"] == net
                                           and r["mask"] == mask)]
                self.cfg.routes.append({"net": net, "mask": mask, "gw": gw})
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view == "iface":
            if len(tokens) >= 2 and \
                    self._match(tokens[1].lower(), ("address",)) == "address":
                if len(tokens) < 4:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                ip, mask = tokens[2], tokens[3]
                if mask.isdigit():
                    mask = str(ipaddress.IPv4Network(
                        f"0.0.0.0/{mask}").netmask)
                ok = True
                try:
                    ipaddress.IPv4Address(ip)
                except ValueError:
                    ok = False
                if not ok:
                    self._p("Error: Wrong parameter found at '^' position.")
                    return
                for i in self.ifports:
                    p = self.cfg.ports[i]
                    if p.get("portswitch", True):
                        self._p("Error: 这是二层口，先 undo portswitch 再配 IP。")
                        return
                    p["ip"], p["mask"] = ip, mask
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view == "vlanif":
            if len(tokens) >= 3 and tokens[2].lower() == "dhcp-alloc":
                v["client"] = True
                v["ip"] = ""
                self._done()
            elif len(tokens) >= 4 and \
                    self._match(tokens[1].lower(), ("address",)) == "address":
                ip = tokens[2]
                mask = tokens[3]
                if mask.isdigit():
                    mask = str(ipaddress.IPv4Network(
                        f"0.0.0.0/{mask}").netmask)
                v["ip"], v["mask"] = ip, mask
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view == "mgmt":
            if len(tokens) >= 4 and \
                    self._match(tokens[1].lower(), ("address",)) == "address":
                ip, mask = tokens[2], tokens[3]
                if mask.isdigit():
                    mask = str(ipaddress.IPv4Network(
                        f"0.0.0.0/{mask}").netmask)
                self.cfg.mgmt["ip"] = ip
                self.cfg.mgmt["mask"] = mask
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view == "loopback":
            if len(tokens) >= 4:
                lb = self.cfg.loopback
                lb["ip"] = tokens[2]
                mask = tokens[3]
                if mask.isdigit():
                    mask = str(ipaddress.IPv4Network(
                        f"0.0.0.0/{mask}").netmask)
                lb["mask"] = mask
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view in ("user", "vlan", "ospf", "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_dhcp(self, node, tokens):
        view = self.view
        if view == "vlanif":
            v = self.cfg.vlanifs.setdefault(
                self.vlan_id, _default_vlanif())
        if view == "system":
            if len(tokens) > 1 and tokens[1].lower() == "snooping":
                self._done()
            elif len(tokens) > 1 and \
                    self._match(tokens[1].lower(), ("enable",)) == "enable":
                self.cfg.dhcp = True
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view == "iface":
            if len(tokens) > 2 and tokens[1].lower() == "snooping":
                sub = tokens[2].lower()
                for i in self.ifports:
                    p = self.cfg.ports[i]
                    if sub == "trusted":
                        p["dhcp_trusted"] = True
                    elif sub == "untrusted":
                        p["dhcp_trusted"] = False
                    elif sub == "enable":
                        p["dhcp_snooping"] = True
                self.cfg.save()
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if view == "vlanif":
            self._vlanif_dhcp(tokens, v)
            return
        if view in ("user", "mgmt", "vlan", "loopback", "ospf", "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_ospf(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view != "system":
            if view in ("user", "iface", "vlanif", "mgmt", "vlan",
                        "loopback", "ospf", "ospf-area"):
                self._p("Error: Unrecognized command found at '^' position.")
            return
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

    @_handler_errors
    def cmd_port(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view != "iface":
            if view in ("user", "system", "vlanif", "mgmt", "vlan",
                        "loopback", "ospf", "ospf-area"):
                self._p("Error: Unrecognized command found at '^' position.")
            return
        raw = tokens[1].lower() if len(tokens) > 1 else ""
        sub = self._match(raw, ("link-type", "default", "trunk",
                                "hybrid")) or ""
        if sub == "link-type":
            lt = self._match(tokens[2].lower() if len(tokens) > 2 else "",
                             ("access", "trunk", "hybrid")) or ""
            if not lt:
                self._p("Error: Incomplete command found at '^' position.")
                return
            for i in self.ifports:
                p = self.cfg.ports[i]
                p["link_type"] = lt
                if lt == "trunk":
                    p["trunk"] = [1]
                    p["trunk_all"] = False
                elif lt == "hybrid":
                    p["pvid"] = 1
                    p["tagged"] = []
                    p["untagged"] = [1]
                else:
                    p["pvid"] = 1
            self._done()
        elif sub == "default":
            if len(tokens) > 2 and self._match(
                    tokens[2].lower(), ("vlan",)) != "vlan":
                self._p("Error: Unrecognized command found at '^' position.")
                return
            vs = self._parse_vlans(tokens[3:]) if len(tokens) > 3 else []
            if not vs:
                self._p("Error: Incomplete command found at '^' position.")
                return
            self.cfg.vlans |= set(vs)
            for i in self.ifports:
                self.cfg.ports[i]["pvid"] = vs[0]
            self._done()
        elif sub == "trunk":
            if len(tokens) > 2 and self._match(
                    tokens[2].lower(), ("pvid",)) == "pvid":
                start = 4 if (len(tokens) > 3 and self._match(
                    tokens[3].lower(), ("vlan",)) == "vlan") else 3
                vs = self._parse_vlans(tokens[start:])
                if not vs:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                self.cfg.vlans |= set(vs)
                for i in self.ifports:
                    self.cfg.ports[i]["pvid"] = vs[0]
                self._done()
                return
            if len(tokens) > 2 and self._match(
                    tokens[2].lower(), ("allow-pass",)) != "allow-pass":
                self._p("Error: Unrecognized command found at '^' position.")
                return
            vs = self._parse_vlans(tokens[4:]) if len(tokens) > 4 else []
            allv = any(t.lower() in ("all", "a") for t in tokens[3:])
            if not vs and not allv:
                self._p("Error: Incomplete command found at '^' position.")
                return
            if any(self.cfg.ports[i]["link_type"] != "trunk"
                   for i in self.ifports):
                self._p("Error: The port is not a trunk port.")
                return
            for i in self.ifports:
                if allv:
                    self.cfg.ports[i]["trunk_all"] = True
                    self.cfg.ports[i]["trunk"] = []
                else:
                    self.cfg.ports[i]["trunk"] = sorted(
                        set(self.cfg.ports[i]["trunk"]) | set(vs))
            if vs:
                self.cfg.vlans |= set(vs)
            self._done()
        elif sub == "hybrid":
            what = self._match(tokens[2].lower() if len(tokens) > 2 else "",
                               ("pvid", "tagged", "untagged")) or ""
            if what == "pvid":
                start = 4 if (len(tokens) > 3 and self._match(
                    tokens[3].lower(), ("vlan",)) == "vlan") else 3
                vs = self._parse_vlans(tokens[start:])
                if not vs:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                self.cfg.vlans |= set(vs)
                for i in self.ifports:
                    self.cfg.ports[i]["pvid"] = vs[0]
                self._done()
            elif what in ("tagged", "untagged"):
                vs = self._parse_vlans(tokens[4:])
                if not vs:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                if any(self.cfg.ports[i]["link_type"] != "hybrid"
                       for i in self.ifports):
                    self._p("Error: The port is not a hybrid port.")
                    return
                self.cfg.vlans |= set(vs)
                for i in self.ifports:
                    p = self.cfg.ports[i]
                    p[what] = sorted(set(p[what]) | set(vs))
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        else:
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_shutdown(self, node, tokens):
        view = self.view
        if view == "vlanif":
            v = self.cfg.vlanifs.setdefault(
                self.vlan_id, _default_vlanif())
        if view == "iface":
            for i in self.ifports:
                self.cfg.ports[i]["shutdown"] = True
            self._done()
        elif view == "vlanif":
            v["shutdown"] = True
            self._done()
        elif view == "mgmt":
            self.cfg.mgmt["shutdown"] = True
            self._done()
        elif view in ("user", "system", "vlan", "loopback", "ospf",
                      "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_description(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view == "iface":
            desc = " ".join(tokens[1:])
            for i in self.ifports:
                self.cfg.ports[i]["desc"] = desc
            self._done()
        elif view == "vlan":
            self.cfg.save()
        elif view in ("user", "system", "vlanif", "mgmt", "loopback", "ospf",
                      "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_portswitch(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view == "iface":
            for i in self.ifports:
                p = self.cfg.ports[i]
                p["portswitch"] = True
                p["ip"] = p["mask"] = ""
                p["link_type"] = "access"
                p["pvid"] = 1
                p["tagged"], p["untagged"] = [], [1]
                p["trunk"], p["trunk_all"] = [1], False
            self._done()
        elif view in ("user", "system", "vlanif", "mgmt", "vlan",
                      "loopback", "ospf", "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_router_id(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view == "ospf":
            ospf = self.cfg.ospf or {"pid": 1, "areas": {}}
            if len(tokens) > 1:
                ospf["router_id"] = tokens[1]
                self.cfg.ospf = ospf
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif view in ("user", "system", "iface", "vlanif", "mgmt", "vlan",
                      "loopback", "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_area(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view == "ospf":
            ospf = self.cfg.ospf or {"pid": 1, "areas": {}}
            self.area = tokens[1] if len(tokens) > 1 else "0.0.0.0"
            if self.area == "0":
                self.area = "0.0.0.0"
            ospf.setdefault("areas", {}).setdefault(self.area, [])
            self.cfg.ospf = ospf
            self.set_view("ospf-area")
        elif view in ("user", "system", "iface", "vlanif", "mgmt", "vlan",
                      "loopback", "ospf-area"):
            self._p("Error: Unrecognized command found at '^' position.")

    @_handler_errors
    def cmd_network(self, node, tokens):
        view = self.view
        if view == "vlanif":
            self.cfg.vlanifs.setdefault(self.vlan_id, _default_vlanif())
        if view == "ospf":
            ospf = self.cfg.ospf or {"pid": 1, "areas": {}}
            if len(tokens) >= 3:
                area = getattr(self, "area", "0.0.0.0") or "0.0.0.0"
                ospf.setdefault("areas", {}).setdefault(area, []).append(
                    {"net": tokens[1], "wild": tokens[2]})
                self.cfg.ospf = ospf
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif view == "ospf-area":
            ospf = self.cfg.ospf or {"pid": 1, "areas": {}}
            if len(tokens) >= 3:
                area = getattr(self, "area", "0.0.0.0")
                if area == "0":
                    area = "0.0.0.0"
                ospf.setdefault("areas", {}).setdefault(area, []).append(
                    {"net": tokens[1], "wild": tokens[2]})
                self.cfg.ospf = ospf
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
        elif view in ("user", "system", "iface", "vlanif", "mgmt", "vlan",
                      "loopback"):
            self._p("Error: Unrecognized command found at '^' position.")

    def _match(self, cmd, names):
        """只做精确匹配；缩写已经由命令树的 canonical_tokens 还原。"""
        return cmd if cmd in names else None

    def _stp(self, toks, in_iface):
        args = [t.lower() for t in toks]
        if args and args[0] == "instance":
            args = args[2:]
        if not args:
            self._p("Error: Incomplete command found at '^' position.")
            return
        sub = args[0]
        if in_iface:
            if sub == "cost":
                if len(args) < 2 or not args[1].isdigit():
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                v = int(args[1])
                for i in self.ifports:
                    self.cfg.ports[i]["stp_cost"] = v
                self._done()
            elif sub == "edged-port":
                on = len(args) > 1 and args[1].startswith("e")
                for i in self.ifports:
                    self.cfg.ports[i]["stp_edged"] = on
                self._done()
            else:
                self._p("Error: Unrecognized command found at '^' position.")
            return
        if sub == "enable":
            self.cfg.stp_enabled = True
            self._done()
        elif sub == "disable":
            self.cfg.stp_enabled = False
            self._done()
        elif sub == "mode":
            m = self._match(args[1] if len(args) > 1 else "",
                            ("mstp", "stp", "rstp"))
            if not m:
                self._p("Error: Unrecognized command found at '^' position.")
                return
            self.cfg.stp_mode = m
            self._done()
        elif sub == "root":
            r = self._match(args[1] if len(args) > 1 else "",
                            ("primary", "secondary"))
            if not r:
                self._p("Error: Incomplete command found at '^' position.")
                return
            self.cfg.stp_root = r
            self._done()
        elif sub == "priority":
            if len(args) < 2 or not args[1].isdigit():
                self._p("Error: Incomplete command found at '^' position.")
                return
            v = int(args[1])
            if v % 4096 or not 0 <= v <= 61440:
                self._p("Error: The priority must be a multiple of 4096 "
                        "(0-61440).")
                return
            self.cfg.stp_priority = v
            self.cfg.stp_root = ""
            self._done()
        else:
            self._p("Error: Unrecognized command found at '^' position.")

    def _display_stp(self, toks):
        brief = any(t.lower().startswith("brief") for t in toks)
        info = self.stp_info() if self.stp_info else None
        cfg = self.cfg
        if info is None:
            info = {"bridge": _bridge_id(
                        cfg.stp_priority if not cfg.stp_root else
                        (0 if cfg.stp_root == "primary" else 4096),
                        cfg.stp_mac(cfg.sysname)),
                    "root": "", "erpc": 0, "rootport": None, "ports": {}}
        ports = info.get("ports") or {}
        if brief:
            self._p("MSTID Port Role STP State Protection Cost Edged")
            for port in sorted(ports):
                row = ports[port]
                self._p(f"   0  {self.if_name(port):<8} {row['role']:<5}"
                        f"{row['state']:<12}{'none':<12}{row['cost']:<6}"
                        f"{'enable' if row['edged'] else 'disable'}")
            self._p("")
            return
        mode = {"stp": "STP", "rstp": "RSTP", "mstp": "MSTP"}.get(
            cfg.stp_mode, "MSTP")
        bridge = info.get("bridge") or ""
        root = info.get("root") or bridge
        is_root = info.get("rootport") is None
        self._p("CIST Global Information:")
        self._p(f" Mode :{mode}")
        self._p(f" CIST Bridge :{bridge}")
        self._p(" Config Times :Hello 2s MaxAge 20s FwDly 15s MaxHop 20")
        self._p(" Active Times :Hello 2s MaxAge 20s FwDly 15s MaxHop 20")
        self._p(f" CIST Root/ERPC :{root} / {info.get('erpc', 0)}"
                + (" (This bridge is the root)" if is_root else ""))
        self._p(f" CIST RegRoot/IRPC :{bridge} / 0")
        if is_root:
            self._p(" CIST RootPortId :0.0")
        else:
            rp = info.get("rootport")
            self._p(f" CIST RootPortId :128.{rp + 1} "
                    f"({self._long(self.if_name(rp))})")
        self._p(" BPDU-Protection :Disabled")
        if cfg.stp_root == "primary":
            self._p(" CIST Root Type :Primary root")
        elif cfg.stp_root == "secondary":
            self._p(" CIST Root Type :Secondary root")
        self._p("CIST Port Information:")
        for port in sorted(ports):
            row = ports[port]
            self._p(f" Port Id :{port + 1}")
            self._p(f" Port Name :{self.if_name(port)}")
            self._p(f" Port State :{'Forwarding' if row['state'] == 'forwarding' else 'Discarding'}")
            self._p(" Port Protocol :Enabled")
        self._p("")

    def _reset(self, toks):
        what = toks[0].lower() if toks else ""
        if what.startswith("arp"):
            self._p("Warning: This operation will reset all dynamic ARP entries, "
                    "and may cause services to be interrupted.")
            self.cfg.arp.clear()
            self._p("Info: The ARP entries are cleared.")
        elif what.startswith("mac"):
            self._p("Info: The MAC address entries are cleared.")
        else:
            self._p("Error: Unrecognized command found at '^' position.")

    def _if_lines(self, i):
        """一个接口在 current-configuration 里的配置行。"""
        p = self.cfg.ports[i]
        out = []
        if p["desc"]:
            out.append(f"description {p['desc']}")
        if p.get("stp_cost"):
            out.append(f"stp cost {p['stp_cost']}")
        if p.get("stp_edged"):
            out.append("stp edged-port enable")
        if not p.get("portswitch", True):
            out.append("undo portswitch")
            if p["ip"]:
                out.append(f"ip address {p['ip']} {_mask_len(p['mask'])}")
        elif p["link_type"] == "access":
            out.append("port link-type access")
            if p["pvid"] != 1:
                out.append(f"port default vlan {p['pvid']}")
        elif p["link_type"] == "trunk":
            out.append("port link-type trunk")
            if p["trunk_all"]:
                out.append("port trunk allow-pass vlan all")
            else:
                out.append("port trunk allow-pass vlan " + " ".join(
                    str(v) for v in sorted(p["trunk"])))
        else:
            out.append("port link-type hybrid")
            out.append(f"port hybrid pvid vlan {p['pvid']}")
            if p["tagged"]:
                out.append("port hybrid tagged vlan " + " ".join(
                    str(v) for v in sorted(p["tagged"])))
            if p["untagged"]:
                out.append("port hybrid untagged vlan " + " ".join(
                    str(v) for v in sorted(p["untagged"])))
        if p["shutdown"]:
            out.append("shutdown")
        if p.get("isolate"):
            out.append("port-isolate enable")
        return out

    def _ping(self, toks):
        if not toks:
            self._p("Error: Incomplete command found at '^' position.")
            return
        # ping [-a src] [-c n] ip（顺序随意）
        src = ""
        ip = ""
        i = 0
        while i < len(toks):
            t = toks[i]
            low = t.lower()
            if low == "-a" and i + 1 < len(toks):
                src = toks[i + 1]
                i += 2
                continue
            if low == "-c" and i + 1 < len(toks):
                i += 2
                continue
            if not ip and t.count(".") == 3:
                ip = t
            i += 1
        if not ip:
            self._p("Error: Incomplete command found at '^' position.")
            return
        count = 5
        for i, t in enumerate(toks):
            if t.lower().startswith("-c") and i + 1 < len(toks) and \
                    toks[i + 1].isdigit():
                count = max(1, min(50, int(toks[i + 1])))
            elif t.isdigit() and i and toks[i - 1].lower() == "-c":
                count = max(1, min(50, int(t)))
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            self._p(f"Error: Wrong parameter found at '^' position.")
            return
        cb = self.ping_cb
        lines = cb(ip, count) if cb else None
        if lines is None:
            self._p("Error: 没有可用的三层接口（先 undo portswitch 并配 IP）。")
            return
        for ln in lines:
            self._p(ln)

    def _vlanif_dhcp(self, toks, v):
        """Vlanif 下的 DHCP 命令：select / relay / server gateway-list。"""
        if len(toks) < 2:
            self._p("Error: Incomplete command found at '^' position.")
            return
        sub = self._match(toks[1].lower(), ("select", "relay", "server"))
        if sub == "select" and len(toks) > 2:
            mode = self._match(toks[2].lower(), ("interface", "relay", "global"))
            if not mode:
                self._p("Error: Incomplete command found at '^' position.")
                return
            if not self.cfg.dhcp:
                self._p("Error: DHCP is not enabled.")
                return
            v["dhcp"] = mode
            self._done()
        elif sub == "relay" and len(toks) > 3 and \
                self._match(toks[2].lower(), ("server-ip",)) == "server-ip":
            v["relay"] = toks[3]
            self._done()
        elif sub == "server" and len(toks) > 3 and \
                self._match(toks[2].lower(), ("gateway-list",)) == "gateway-list":
            v["gw_list"] = list(toks[3:])
            self._done()
        elif sub == "server" and len(toks) > 3 and toks[2].lower() == "option":
            # dhcp server option 43 sub-option 2 ip-address 192.168.11.2
            v["option43"] = toks[-1]
            self._done()
        elif sub is None and len(toks) > 2 and toks[1].lower() == "select":
            self._p("Error: Incomplete command found at '^' position.")
        else:
            self._p("Error: Unrecognized command found at '^' position.")

    def _done(self):
        self.cfg.save()
        self._changed()
        self._p("")

    def _changed(self):
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    # ---------- ? 帮助 ----------
    def _help_list(self, table, prefix, buf, pos):
        self.out.append("?")
        self._p("")
        for cmd, desc in table:
            if prefix and not cmd.startswith(prefix):
                continue
            self._p(f"  {cmd:<24} {desc}")
        self.out.append(self.prompt() + " " + buf)
        back = len(buf) - pos
        if back > 0:
            self.out.append(f"\x1b[{back}D")

    def help(self, buf="", pos=None):
        self.help_with_tree(buf, pos)

    def complete(self, buf, pos):
        return self.complete_with_tree(buf, pos)

    # ---------- 参数解析 ----------
    def _parse_vlans(self, toks):
        out = []
        i = 0
        while i < len(toks):
            t = toks[i].lower()
            if t == "to" and out and i + 1 < len(toks):
                try:
                    end = int(toks[i + 1])
                except ValueError:
                    break
                out.extend(range(out[-1] + 1, end + 1))
                i += 2
                continue
            if t.isdigit():
                out.append(int(t))
            i += 1
        return [v for v in out if 1 <= v <= 4094]

    def _parse_ifaces(self, toks):
        if not toks:
            return []
        # 手册里的写法是 "interface GE 1/0/1" / "GE 1/0/5 to GE 1/0/10"，
        # 接口名和后缀之间有一个空格，先合并再解析范围。
        merged = []
        i = 0
        while i < len(toks):
            t = toks[i]
            if (t.lower() in ("ge", "g", "gigabitethernet", "xge")
                    and i + 1 < len(toks) and "/" in toks[i + 1]):
                merged.append(t + toks[i + 1])
                i += 2
            else:
                merged.append(t)
                i += 1
        toks = merged
        first = toks[0]
        ports = [self._if_index(first)]
        if len(toks) >= 3 and toks[1].lower() == "to":
            a = self._if_index(first)
            b = self._if_index(toks[2])
            if a is not None and b is not None and a <= b:
                ports = list(range(a, b + 1))
        return [p for p in ports if p is not None]

    def _if_index(self, name):
        s = name.lower()
        s = s.replace("gigabitethernet", "ge")
        if s.startswith("g") and not s.startswith("ge"):
            s = "ge" + s[1:]
        for i in range(self.cfg.port_count):
            if s == self.if_name(i).lower():
                return i
        return None

    # ---------- display ----------
    def _display(self, toks):
        if not toks:
            self._p("Error: Incomplete command found at '^' position.")
            return
        sub = toks[0].lower()
        sub = self._match(sub, ("vlan", "interface", "mac-address", "ip",
                                "port", "current-configuration",
                                "version", "arp", "stp")) or sub
        if sub in ("current", "this"):
            sub = "current-configuration"
        if sub == "vlan":
            self._display_vlan(toks[1:])
        elif sub == "interface":
            self._display_if(toks[1:])
        elif sub == "ip":
            self._display_ip(toks[1:])
        elif sub == "port":
            self._display_port(toks[1:])
        elif sub == "mac-address":
            self._display_mac(toks[1:])
        elif sub == "arp":
            self._display_arp()
        elif sub == "stp":
            self._display_stp(toks[1:])
        elif sub in ("current-configuration",):
            self._p("")
            for line in self.cfg.config_text(self.if_name).splitlines():
                self._p(line)
            for line in self.svc_text():
                self._p(line)
            self._p("")
        elif sub == "version":
            self._p("Huawei Versatile Routing Platform Software")
            self._p("ENSP-LSW Software, Version 1.0")
            self._p("Copyright (C) 2000-2020 HUAWEI TECH CO., LTD")
        else:
            self._p("Error: Unrecognized command found at '^' position.")

    def _display_pool(self, toks):
        """display ip pool interface Vlanif101 [used]"""
        vid = None
        used_only = any(t.lower() == "used" for t in toks)
        for t in toks:
            low = t.lower()
            if low.startswith("vlanif"):
                try:
                    vid = int(low[6:])
                except ValueError:
                    vid = None
        if vid is None:
            self._p("Error: Incomplete command found at '^' position.")
            return
        v = self.cfg.vlanifs.get(vid) or {}
        ip, mask = v.get("ip"), v.get("mask") or "255.255.255.0"
        if not ip:
            self._p(f"Error: The Vlanif{vid} has no IP address.")
            return
        import ipaddress
        net = ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)
        gw = (v.get("gw_list") or [ip])[0]
        leases = (self.cfg.dhcp_leases.get(str(vid)) or {})
        self._p(f"  Pool-name         : Vlanif{vid}")
        self._p("  Position          : Interface")
        self._p(f"  Gateway-0         : {gw}")
        self._p(f"  Network           : {net.network_address}")
        self._p(f"  Mask              : {net.netmask}")
        self._p(f"  Address Statistic: Total :{net.num_addresses - 2:<10} "
                f"Used :{len(leases):<6} Idle :"
                f"{max(net.num_addresses - 2 - len(leases), 0)}")
        self._p("  Network section")
        self._p("Start            End              Total  Used  Idle")
        hosts = list(net.hosts())
        if hosts:
            self._p(f"{hosts[0]!s:<16} {hosts[-1]!s:<16} "
                    f"{len(hosts):<6} {len(leases):<5} "
                    f"{max(len(hosts) - len(leases), 0)}")
        if used_only:
            self._p("")
            self._p("IP address       MAC address      Lease")
            for mac, ent in leases.items():
                self._p(f'{ent.get("ip", ""):<16} {mac:<16} 1d 0h 0m')

    def _display_arp(self):
        rows = []
        for ip, v in self.cfg.arp.items():
            rows.append((ip, v))
        rows.sort(key=lambda r: ipaddress.IPv4Address(r[0]))
        self._p("ARP Entry Types: D - Dynamic, S - Static, I - Interface")
        self._p("EXP: Expire-time")
        self._p("IP ADDRESS      MAC ADDRESS     EXPIRE(M) TYPE        "
                "INTERFACE")
        self._p("-" * 79)
        for ip, v in rows:
            port = v.get("port")
            name = self.if_name(port) if port is not None else "-"
            self._p(f"{ip:<16}{v.get('mac', '-'):<16}"
                    f"{'20':<12}{'D-3':<12}{name}")
        self._p("-" * 79)
        self._p(f"Total:{len(rows)}  Dynamic:{len(rows)}  Static:0  "
                f"Interface:0")
        self._p("")

    def run_script(self, text):
        """把一份 VRP 配置文本逐行喂进来（'#' 注释行跳过）。

        配置文件的命令默认在系统视图下解析，所以先切到 system。
        """
        self.set_view("system")
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("!"):
                continue
            # 配置文件用缩进表示子视图命令；顶格的全局命令在系统视图解析。
            if raw[:1] not in (" ", "\t") and self.view not in (
                    "user", "system"):
                self.set_view("system")
            self.execute(line)
        self.out = []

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
        self._p("Port                    Link Type    PVID  Trunk VLAN List")
        self._p("-" * 78)
        for i in sorted(self.cfg.ports):
            p = self.cfg.ports[i]
            lt = p["link_type"]
            if not p.get("portswitch", True):
                self._p(f"{self._long(self.if_name(i)):<23} {'route':<12} "
                        f"{'-':<5} -")
                continue
            if lt == "access" or lt == "hybrid":
                trunk = "-"
            elif p["trunk_all"]:
                trunk = "all"
            else:
                trunk = self._vlan_ranges(p["trunk"])
            self._p(f"{self._long(self.if_name(i)):<23} {lt:<12} "
                    f"{p['pvid']:<5} {trunk}")
        m = self.cfg.mgmt
        self._p(f"{'MEth0/0/0':<23} {'-':<12} {'-':<5} -")
        self._p("")

    def _display_ip(self, toks):
        if not toks:
            self._p("Error: Incomplete command found at '^' position.")
            return
        sub = self._match(toks[0].lower(), ("interface", "routing-table",
                                             "pool"))
        if sub == "pool":
            self._display_pool(toks[1:])
            return
        if sub == "interface":
            brief = len(toks) > 1 and self._match(
                toks[1].lower(), ("brief",)) == "brief"
            if not brief:
                # display ip interface Vlanif 101 / Vlanif101
                vid = None
                rest = [t.lower() for t in toks[1:]]
                for i, low in enumerate(rest):
                    if not low.startswith("vlanif"):
                        continue
                    tail = low[len("vlanif"):]
                    if tail.isdigit():
                        vid = int(tail)
                        break
                    if i + 1 < len(rest) and rest[i + 1].isdigit():
                        vid = int(rest[i + 1])
                        break
                if vid is None:
                    self._p("Error: Incomplete command found at '^' position.")
                    return
                v = self.cfg.vlanifs.get(vid) or {}
                ip = v.get("ip") or ""
                self._p(f"Vlanif{vid} current state :")
                self._p("UP")
                self._p("Line protocol current state : UP")
                if v.get("client") and not ip:
                    lease = (self.cfg.dhcp_leases.get(str(vid)) or {})
                    ip = lease.get("ip") or ""
                if ip:
                    who = "allocated by DHCP" if v.get("client") else "not set"
                    self._p(f"Internet Address is {who}, "
                            f"{ip}/{self._mask_len(v.get('mask') or '255.255.255.0')}")
                else:
                    self._p("Internet Address is unassigned")
                self._p("")
                return
            self._p("Interface                   IP Address/Mask      Physical   Protocol")
            for i in sorted(self.cfg.ports):
                p = self.cfg.ports[i]
                if p.get("portswitch", True) or not p.get("ip"):
                    continue
                up = not p["shutdown"] and self.link_state(i)
                self._p(f"{self.if_name(i):<27} "
                        f"{p['ip'] + '/' + str(_mask_len(p['mask'])):<20} "
                        f"{'up' if up else 'down':<10} {'up' if up else 'down'}")
            for vid in sorted(self.cfg.vlanifs):
                v = self.cfg.vlanifs[vid]
                up = (not v.get("shutdown") and vid in self.cfg.vlans
                      and any(vid in self.cfg.allowed(i) and self.link_state(i)
                              for i in self.cfg.ports))
                ipm = (f"{v['ip']}/{self._mask_len(v['mask'])}"
                       if v.get("ip") else "unassigned")
                self._p(f"Vlanif{vid:<21} {ipm:<20} "
                        f"{'up' if up else 'down':<10} {'up' if up else 'down'}")
            m = self.cfg.mgmt
            mip = (f"{m['ip']}/{self._mask_len(m['mask'])}"
                   if m.get("ip") else "unassigned")
            mup = not m.get("shutdown")
            self._p(f"{'MEth0/0/0':<27} {mip:<20} "
                    f"{'up' if mup else 'down':<10} {'up' if mup else 'down'}")
            self._p("")
        elif sub == "routing-table":
            self._p("Route Flags: R - relay, D - download to fib")
            self._p("-" * 79)
            self._p("Routing Tables: Public")
            self._p("Destination/Mask    Proto   Pre  Cost      Flags NextHop         Interface")
            import ipaddress as _ip
            for vid in sorted(self.cfg.vlanifs):
                v = self.cfg.vlanifs[vid]
                if not v.get("ip"):
                    continue
                plen = self._mask_len(v.get("mask") or "255.255.255.0")
                net = _ip.IPv4Network(f'{v["ip"]}/{plen}', strict=False)
                self._p(f"{v['ip']}/32        Direct  0    0           D   127.0.0.1       Vlanif{vid}")
                self._p(f"{net.network_address}/{plen}{'':<10}Direct  0    0           "
                        f"D   {v['ip']:<15} Vlanif{vid}")
            lb = getattr(self.cfg, "loopback", {}) or {}
            if lb.get("ip"):
                self._p(f"{lb['ip']}/32        Direct  0    0           D   127.0.0.1       LoopBack0")
            for r in getattr(self.cfg, "ospf_routes", []) or []:
                self._p(f'{r["net"]}/{self._mask_len(r["mask"])}'
                        f"{'':<10}OSPF    10   2           "
                        f"D   {r['gw']:<15} Vlanif{self._vif_for_gw(r['gw'])}")
            for r in self.cfg.routes:
                self._p(f"{r['net']}/{_mask_len(r['mask'])}"
                        f"{'':<10}Static  60   0           D   {r['gw']:<15} "
                        f"{self.if_name(self.cfg.l3_port_for(r['gw']) or 0)}")
            self._p("")
        else:
            self._p("Error: Unrecognized command found at '^' position.")

    def _vif_for_gw(self, gw):
        """display 用：下一跳落在哪个 Vlanif 网段里。"""
        import ipaddress as _ip
        for vid in sorted(self.cfg.vlanifs):
            v = self.cfg.vlanifs[vid]
            if not v.get("ip"):
                continue
            try:
                net = _ip.IPv4Network(f'{v["ip"]}/'
                                      f'{self._mask_len(v.get("mask") or "255.255.255.0")}',
                                      strict=False)
                if _ip.IPv4Address(gw) in net:
                    return vid
            except ValueError:
                continue
        return 1

    @staticmethod
    def _mask_len(mask):
        try:
            return __import__("ipaddress").IPv4Network(
                f"0.0.0.0/{mask}").prefixlen
        except Exception:
            return 24

    def _display_vlan(self, toks):
        want = None
        if toks and toks[0].isdigit():
            want = int(toks[0])
        vids = sorted(self.cfg.vlans) if want is None else [want]
        self._p(f"The total number of vlans is : {len(self.cfg.vlans)}")
        self._p("-" * 79)
        self._p("U: Up;         D: Down;         TG: Tagged;         UT: Untagged;")
        self._p("-" * 79)
        self._p("VID  Type    Ports")
        self._p("-" * 79)
        for v in vids:
            if v not in self.cfg.vlans:
                continue
            ut, tg = [], []
            for i in sorted(self.cfg.ports):
                p = self.cfg.ports[i]
                if v not in self.cfg.allowed(i):
                    continue
                state = "U" if self.link_state(i) else "D"
                name = self.if_name(i)
                if v in self.cfg.tagged_vlans(i):
                    tg.append(f"{name}({state})")
                else:
                    ut.append(f"{name}({state})")
            txt = ""
            if ut:
                txt = "UT:" + " ".join(ut)
            if tg:
                txt += ("  " if txt else "") + "TG:" + " ".join(tg)
            self._p(f"{v:<4} common  {txt}")
        self._p("")

    def _display_if(self, toks):
        if toks and self._match(toks[0].lower(), ("brief",)) == "brief":
            self._p("PHY: Physical")
            self._p("*down: administratively down")
            self._p("Interface                   PHY   Protocol InUti OutUti   inErrors  outErrors")
            for i in sorted(self.cfg.ports):
                p = self.cfg.ports[i]
                name = self._long(self.if_name(i))
                if p["shutdown"]:
                    phy = "*down"
                elif not p.get("portswitch", True):
                    phy = "up" if self.link_state(i) else "down"
                else:
                    phy = "up" if self.link_state(i) else "down"
                proto = "up" if phy == "up" else "down"
                self._p(f"{name:<27} {phy:<5} {proto:<8}    0%     0%          0          0")
            m = self.cfg.mgmt
            phy = "*down" if m.get("shutdown") else "up"
            self._p(f"{'MEth0/0/0':<27} {phy:<5} {('up' if phy == 'up' else 'down'):<8}    0%     0%          0          0")
            self._p("")
            return
        raw = "".join(t.lower() for t in toks)
        if raw.startswith("vlanif"):
            tail = raw[6:]
            if not tail.isdigit() or int(tail) not in self.cfg.vlanifs:
                self._p("Error: The interface does not exist.")
                return
            vid = int(tail)
            v = self.cfg.vlanifs[vid]
            state = "DOWN" if v.get("shutdown") else "UP"
            self._p(f"Vlanif{vid} current state : {state}")
            self._p("Line protocol state : " + ("DOWN" if state == "DOWN" else "UP"))
            if v.get("ip"):
                self._p(f"  Internet Address is {v['ip']}/"
                        f"{_mask_len(v['mask'])}")
            self._p("")
            return
        if raw.startswith("meth"):
            m = self.cfg.mgmt
            state = "DOWN" if m.get("shutdown") else "UP"
            self._p(f"MEth0/0/0 current state : {state}")
            self._p("Line protocol state : " + ("DOWN" if state == "DOWN" else "UP"))
            if m.get("ip"):
                self._p(f"  Internet Address is {m['ip']}/"
                        f"{_mask_len(m['mask'])}")
            self._p("")
            return
        if raw.startswith("loopback"):
            lb = self.cfg.loopback
            self._p("LoopBack0 current state : UP")
            self._p("Line protocol state : UP")
            if lb.get("ip"):
                self._p(f"  Internet Address is {lb['ip']}/"
                        f"{_mask_len(lb.get('mask') or '255.255.255.255')}")
            self._p("")
            return
        if toks:
            ports = self._parse_ifaces(toks)
            if not ports:
                self._p("Error: Wrong parameter found at '^' position.")
                return
        else:
            ports = self.ifports or sorted(self.cfg.ports)
        for i in ports:
            p = self.cfg.ports[i]
            self._p(f"{self._long(self.if_name(i))} current state : "
                    + ("DOWN" if p["shutdown"] or not self.link_state(i) else "UP"))
            if not p.get("portswitch", True):
                self._p("  Port link-type: route")
                if p["ip"]:
                    self._p(f"  Internet Address is {p['ip']}/"
                            f"{_mask_len(p['mask'])}")
            else:
                self._p(f"  Port link-type: {p['link_type']}")
                self._p(f"  PVID: {p['pvid']}")
                if p["link_type"] == "hybrid":
                    self._p("  Tagged   VLAN ID : " + (
                        " ".join(str(v) for v in sorted(p["tagged"])) or "-"))
                    self._p("  Untagged VLAN ID : " + (
                        " ".join(str(v) for v in sorted(p["untagged"])) or "-"))
            self._p("")

    def _display_mac(self, toks):
        vlan = None
        for i, t in enumerate(toks):
            if t.lower() == "vlan" and i + 1 < len(toks) and toks[i + 1].isdigit():
                vlan = int(toks[i + 1])
        rows = self.mac_table(vlan)
        if not rows:
            self._p("The number of MAC address entries is 0.")
            return
        self._p(f"The number of MAC address entries is {len(rows)}.")
        self._p("-" * 79)
        self._p("MAC Address    VLAN/VSI                          Port")
        self._p("-" * 79)
        for r in rows:
            name = self.if_name(r["port"]) if r["port"] is not None else "?"
            typ = "dynamic"
            self._p(f"{r['mac']:<17} {r['vlan']}/{typ:<26}{name}")
        self._p("")
