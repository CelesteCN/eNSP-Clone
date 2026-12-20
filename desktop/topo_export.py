#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本项目拓扑导出成 eNSP 2019 的 .topo（明文 XML）。

对照 eNSP 自带 examples 里的真实文件写的，字段和顺序都照抄：
  <dev id name model settings com_port bootmode cx cy edit_left edit_top>
    <slot number="slot17" isMainBoard="1"><interface .../></slot>
  <lines><line srcDeviceID destDeviceID><interfacePair lineName="Copper" .../></line></lines>

设备映射：router -> NE40E（主控 GE0/0/0..9，10 个口），pc -> PC（1 个 GE 口，
IP 走 eNSP 的 -simpc_* settings 字符串，这样原版 eNSP 打开就能看到 PC 的地址）。
"""
from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

MODEL_OF = {"router": "NE40E", "switch": "S5700", "cloud": "Cloud", "pc": "PC"}

# 每种设备导出时声明的接口（照 eNSP 的 <interface sztype= interfacename= count=>）
IFACES_OF = {
    "router": [("Ethernet", "GE", 10)],
    "switch": [("Ethernet", "GE", 10)],
    "cloud": [("Ethernet", "Ethernet", 24)],
    "pc": [("Ethernet", "GE", 1)],
}


def _pc_settings(pc: dict) -> str:
    """eNSP 的 PC 用一串 -simpc_* 参数存地址。"""
    if not pc:
        return ""
    ip = pc.get("ip") or "0.0.0.0"
    mask = pc.get("mask") or "0.0.0.0"
    gw = pc.get("gateway") or "0.0.0.0"
    dns1 = pc.get("dns1") or "0.0.0.0"
    dns2 = pc.get("dns2") or "0.0.0.0"
    mac = pc.get("mac") or "54-89-98-00-00-01"
    return (f" -simpc_ip {ip}  -simpc_mask {mask}  -simpc_gateway {gw}  "
            f"-simpc_mac {mac}  -simpc_mc_dstip 0.0.0.0  "
            f"-simpc_mc_dstmac 00-00-00-00-00-00  "
            f"-simpc_dns1 {dns1}  -simpc_dns2 {dns2}  -simpc_dhcp_state 0  "
            f"-simpc_dhcpv6_state 0  -simpc_dns_auto_state 0 ")


def _uuid(dev_id: str) -> str:
    """我们的 id 是 12 位 hex，eNSP 要标准 GUID 形状；稳定映射，重导不变。"""
    h = (dev_id + "0" * 32)[:32].upper()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def export(topo: dict, path) -> Path:
    devices = topo.get("devices", [])
    links = topo.get("links", [])
    out = ['<?xml version="1.0" encoding="UNICODE" ?>', "<topo>", "    <devices>"]
    for i, d in enumerate(devices):
        model = d.get("model") or MODEL_OF.get(d["type"], "NE40E")
        x, y = float(d.get("x", 120)), float(d.get("y", 120))
        settings = _pc_settings(d.get("pc")) if d["type"] == "pc" else ""
        com_port = 0 if d["type"] == "pc" else 2000 + i
        bootmode = 1 if d["type"] == "pc" else 0
        out.append(
            f'        <dev id="{_uuid(d["id"])}" name="{escape(d["name"])}" '
            f'model="{model}" settings="{escape(settings)}" com_port="{com_port}" '
            f'bootmode="{bootmode}" cx="{x:.6f}" cy="{y:.6f}" '
            f'edit_left="{int(x) + 27}" edit_top="{int(y) + 54}">')
        out.append('            <slot number="slot17" isMainBoard="1">')
        for sztype, name, count in IFACES_OF.get(d["type"], []):
            out.append(f'                <interface sztype="{sztype}" '
                       f'interfacename="{name}" count="{count}" />')
        out.append("            </slot>")
        out.append("        </dev>")
    out.append("    </devices>")
    out.append("    <lines>")
    for l in links:
        a = f"{float(l.get('src_x', 0)):.6f}"
        out.append(f'        <line srcDeviceID="{_uuid(l["a"])}" '
                   f'destDeviceID="{_uuid(l["b"])}">')
        out.append(
            f'            <interfacePair lineName="Copper" '
            f'srcIndex="{int(l["a_port"])}" srcBoundRectIsMoved="0" '
            f'srcBoundRect_X="{a}" srcBoundRect_Y="{a}" '
            f'srcOffset_X="0.000000" srcOffset_Y="0.000000" '
            f'tarIndex="{int(l["b_port"])}" tarBoundRectIsMoved="0" '
            f'tarBoundRect_X="{a}" tarBoundRect_Y="{a}" '
            f'tarOffset_X="0.000000" tarOffset_Y="0.000000" />')
        out.append("        </line>")
    out.append("    </lines>")
    out.append("</topo>")
    p = Path(path)
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    return p


def topo_from_state(state: dict) -> dict:
    """从后端 /api/state 取当前拓扑（含 PC 地址）。"""
    return state.get("topology", {})


if __name__ == "__main__":
    import json
    import sys
    import urllib.request

    with urllib.request.urlopen("http://127.0.0.1:8010/api/state", timeout=10) as f:
        st = json.loads(f.read().decode())
    out = sys.argv[1] if len(sys.argv) > 1 else str(Path.cwd() / "export_test.topo")
    print("导出:", export(topo_from_state(st), out))
