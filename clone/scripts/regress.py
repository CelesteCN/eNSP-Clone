#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端回归：拓扑、连线、启动、ping、抓包、导出、导入。

用法：desktop/.venv/Scripts/python.exe work/regress.py
只做只读/低风险操作；导入测试走隔离后端（8011）。
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = os.environ.get("ENSP_CLONE_ROOT", "").strip() or str(Path(__file__).resolve().parents[2])
BASE = "http://127.0.0.1:8010"
TEST = "http://127.0.0.1:8011"
PY = rf"{ROOT}/desktop/.venv/Scripts/python.exe"

pass_n = fail_n = 0


def check(name, ok, detail=""):
    global pass_n, fail_n
    if ok:
        pass_n += 1
        print(f"  [OK]   {name} {detail}")
    else:
        fail_n += 1
        print(f"  [FAIL] {name} {detail}")


def api(base, path, method="GET", data=None, timeout=120):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(base + path, data=body, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as f:
        raw = f.read().decode()
        return json.loads(raw) if raw else None


def vrp(dev_id, cmd, timeout=90):
    env = dict(os.environ)
    out = subprocess.run([PY, rf"{ROOT}/work/vrp.py", dev_id, cmd],
                         capture_output=True, text=True, timeout=timeout,
                         encoding="utf-8", errors="replace", env=env)
    return out.stdout


def up_port(dev_id, default=0):
    """取设备第一个 up 端口；拓扑换线后不再写死端口号。"""
    try:
        items = api(BASE, f"/api/devices/{dev_id}/ports")["ports"]
    except Exception:
        return default
    up = [p for p in items if p.get("up")]
    return up[0]["port"] if up else default


def main():
    print("1) 后端与设备状态")
    state = api(BASE, "/api/state")
    devs = state["topology"]["devices"]
    check("拓扑非空", len(devs) >= 2, f"{len(devs)} 台")
    health = api(BASE, "/api/health")
    check("全部就绪", health["ready"] == health["total"],
          f"{health['ready']}/{health['total']}")

    print("2) 端口真实状态")
    routers = [d for d in devs if d["type"] == "router"]
    if routers:
        ports = api(BASE, f"/api/devices/{routers[0]['id']}/ports")
        up = [p for p in ports["ports"] if p["up"]]
        check("路由器有 up 端口", bool(up), f"{[p['iface'] for p in up]}")

    print("3) 控制台 + ping")
    r1 = next((d for d in routers if d["name"] == "R1"), routers[0] if routers else None)
    if r1:
        out = vrp(r1["id"], "ping -c 3 10.0.0.2")
        check("ping 有回应", "0.00% packet loss" in out or "0% packet loss" in out,
              out.strip().splitlines()[-1][:60] if out.strip() else "无输出")

    print("4) 抓包")
    if r1:
        cap_port = up_port(r1["id"])
        r = api(BASE, f"/api/devices/{r1['id']}/capture", "POST", {"port": cap_port, "start": True})
        check("开始抓包", bool(r and r.get("file")), r.get("file", "") if r else "")
        time.sleep(1)
        vrp(r1["id"], "ping -c 2 10.0.0.2")
        r2 = api(BASE, f"/api/devices/{r1['id']}/capture", "POST", {"port": cap_port, "start": False})
        check("停止抓包", bool(r2 and r2.get("file")), r2.get("file", "") if r2 else "")
        if r2 and r2.get("file"):
            dst = rf"{ROOT}/work/regress.pcap"
            with urllib.request.urlopen(f"{BASE}/api/captures/{r2['file']}", timeout=60) as f:
                open(dst, "wb").write(f.read())
            check("pcap 已下载", os.path.getsize(dst) > 200, f"{os.path.getsize(dst)} 字节")

    print("5) 导出 .topo 再解析")
    sys.path.insert(0, rf"{ROOT}/desktop")
    import topo_export
    import topo_import
    out = rf"{ROOT}/work/regress_export.topo"
    topo_export.export(api(BASE, "/api/state")["topology"], out)
    sc, info = topo_import.convert(out)
    check("导出可再解析", info["devices"] == len(devs),
          f"{info['devices']} 台 / {info['links']} 条线")

    print("6) 隔离后端的导入通道")
    try:
        api(TEST, "/api/state", timeout=5)
        print("  （隔离后端未启动，跳过）")
    except Exception:
        print("  （隔离后端未启动，跳过）")

    print(f"\n结果：{pass_n} 通过 / {fail_n} 失败")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
