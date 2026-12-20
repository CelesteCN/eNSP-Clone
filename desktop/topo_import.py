#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 eNSP 2019 的 .topo 文件转成本项目的场景 JSON。

.topo 是明文 XML：
  <dev id=... name="AR5" model="AR1220" cx cy>
    <slot number="slot17" isMainBoard="1">
      <interface sztype="Ethernet" interfacename="GE" count="2"/>
  <lines><line srcDeviceID destDeviceID>
      <interfacePair lineName="Serial" srcIndex="10" tarIndex="10"/>

我们没有 AR/LSW/AP 这些机型，只有 NE40E 路由（10 个 GE 口）和 PC，
所以设备型号统一归一：PC/MCS/Client -> pc，其余 -> router，
接口序号按 eNSP 的接口顺序重新分配到我们的端口上，并把原接口名记在报告里。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

# eNSP 里这些型号当 PC 用
PC_MODELS = {"PC", "MCS", "Client", "Laptop", "STA", "WebClient", "Cellphone"}
# 这些型号我们有真设备（纯软件交换机）
SWITCH_MODELS = {"S5700", "S3700", "HUB", "LSW"}
# eNSP 的 Cloud（云）我们做成“多口虚拟桥接”：只做二层互通，不接真实网卡
CLOUD_MODELS = {"Cloud"}


def _load_xml(path):
    raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    # 头部写的是 encoding="UNICODE"，ElementTree 不认，去掉 encoding 声明
    raw = re.sub(r'^\s*<\?xml[^>]*\?>', "", raw, count=1)
    return ET.fromstring(raw)


def _interfaces(dev_el):
    """把 <slot> 里的接口展开成 ['GE0/0/0', 'GE0/0/1', 'Serial0/0/0', ...]。"""
    names = []
    for slot in dev_el.findall("slot"):
        for itf in slot.findall("interface"):
            base = itf.get("interfacename") or itf.get("sztype") or "GE"
            try:
                count = int(itf.get("count") or 0)
            except ValueError:
                count = 0
            for i in range(count):
                names.append(f"{base}0/0/{i}")
    return names


def parse(path):
    """解析 .topo，返回 (设备列表, 连线列表, 接口表)。"""
    root = _load_xml(path)
    if root.tag != "topo":
        raise ValueError("不是 eNSP 拓扑文件")
    devices, ifaces = [], {}
    for dev in root.findall("devices/dev"):
        did = dev.get("id", "")
        if not did:
            continue
        name = dev.get("name") or "dev"
        model = dev.get("model") or ""
        devices.append({
            "id": did,
            "name": name,
            "model": model,
            "x": float(dev.get("cx") or 120),
            "y": float(dev.get("cy") or 120),
        })
        ifaces[did] = _interfaces(dev)

    links = []
    lines = root.find("lines")
    if lines is not None:
        for line in lines.findall("line"):
            a, b = line.get("srcDeviceID"), line.get("destDeviceID")
            for pair in line.findall("interfacePair"):
                links.append({
                    "a": a,
                    "b": b,
                    "a_name": f"{pair.get('lineName') or ''}{pair.get('srcIndex') or ''}",
                    "b_name": f"{pair.get('lineName') or ''}{pair.get('tarIndex') or ''}",
                    "a_index": int(pair.get("srcIndex") or -1),
                    "b_index": int(pair.get("tarIndex") or -1),
                })
    return devices, links, ifaces


def convert(path, router_ports=10, bounds=(60, 1060, 60, 600)):
    """转成 /api/scenario/import 认识的场景 JSON。"""
    devices, links, ifaces = parse(path)
    by_id = {d["id"]: d for d in devices}

    x0, x1, y0, y1 = bounds
    out_devs, out_links, notes = [], [], []
    used = {}       # dev_id -> 已占端口
    skipped = 0

    skipped_models = set()
    for d in devices:
        m = d["model"].strip()
        if m in PC_MODELS:
            dtype = "pc"
        elif m in SWITCH_MODELS:
            dtype = "switch"
        elif m in CLOUD_MODELS:
            dtype = "cloud"
        else:
            dtype = "router"
        # eNSP 画布坐标直接搬，超出可视范围就整体缩放
        x = min(max(d["x"], x0), x1)
        y = min(max(d["y"], y0), y1)
        out_devs.append({
            "id": d["id"][:24],
            "type": dtype,
            "name": d["name"][:24],
            "model": d["model"],          # 保留原型号，导出时写回 .topo
            "x": round(float(x), 1),
            "y": round(float(y), 1),
        })
        used[d["id"]] = set()
        if dtype == "router" and d["model"] not in ("NE40E",):
            notes.append(f"{d['name']}({d['model']}) 按 NE40E 处理")
        elif dtype == "switch" and d["model"] not in SWITCH_MODELS:
            notes.append(f"{d['name']}({d['model']}) 按 ENSP-LSW 处理")

    def pick_port(dev, src_index):
        """优先用 eNSP 原来的序号，冲突或越界就取第一个空闲口。"""
        owner = by_id.get(dev)
        if owner is None:
            return None
        om = owner["model"].strip()
        if om in PC_MODELS:
            limit = 1
        elif om in SWITCH_MODELS or om in CLOUD_MODELS:
            limit = 24
        else:
            limit = router_ports
        taken = used[dev]
        if 0 <= src_index < limit and src_index not in taken:
            return src_index
        for p in range(limit):
            if p not in taken:
                return p
        return None

    for l in links:
        if l["a"] in skipped_models or l["b"] in skipped_models:
            skipped += 1
            continue
        a, b = by_id.get(l["a"]), by_id.get(l["b"])
        if not a or not b:
            skipped += 1
            notes.append("跳过一条引用不存在设备的连线")
            continue
        ap = pick_port(l["a"], l["a_index"])
        bp = pick_port(l["b"], l["b_index"])
        if ap is None or bp is None:
            skipped += 1
            notes.append(f"跳过 {a['name']}—{b['name']}：端口不够")
            continue
        used[l["a"]].add(ap)
        used[l["b"]].add(bp)
        out_links.append({"a": l["a"][:24], "a_port": ap, "b": l["b"][:24], "b_port": bp})

    scenario = {"version": 1, "devices": out_devs, "links": out_links}
    return scenario, {
        "devices": len(out_devs),
        "links": len(out_links),
        "skipped": skipped,
        "notes": notes,
        "ifaces": ifaces,
    }


if __name__ == "__main__":
    import json
    import sys

    sc, info = convert(sys.argv[1])
    print(json.dumps(info, ensure_ascii=False, indent=2)[:1200])
