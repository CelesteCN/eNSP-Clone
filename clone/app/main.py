from __future__ import annotations

import threading

import ipaddress
import json
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import store
from .catalog import AP_COVER_RADIUS, CATALOG, if_name, pcish
from .cmdtree_svc import cmdtree_status
from .driver import Driver

app = FastAPI(title="eNSP Clone MVP")
START_LOCK = threading.Lock()
drv = Driver()


@app.on_event("startup")
def _relink_on_startup():
    """后端重启后把连线重新接上。

    连线用的是进程内的用户态二层转发线程，进程一死转发就断了，
    但容器和 veth 都还在。所以启动时按拓扑重新 up + 
    重建转发，否则重启后端（或重开程序）会让所有链路静默失效。
    """
    try:
        topo = store.load()
    except Exception:
        return
    try:
        if any(drv.status(d) == "running" for d in topo["devices"]):
            drv.rewire(topo)
    except Exception as e:
        print(f"[startup] 重连失败: {e}")
WEB = Path(__file__).resolve().parent.parent / "web"
app.mount("/static", StaticFiles(directory=WEB), name="static")


class NewDevice(BaseModel):
    type: str
    x: float = 120
    y: float = 120
    icon: str = ""


class MoveDevice(BaseModel):
    x: float | None = None
    y: float | None = None
    name: str | None = None


class NewLink(BaseModel):
    a: str
    a_port: int = -1
    b: str
    b_port: int = -1


class PcConfig(BaseModel):
    ip: str = ""
    mask: str = "255.255.255.0"
    gateway: str = ""
    dns1: str = ""
    dns2: str = ""


class WifiBody(BaseModel):
    ap: str = ""


class WlanBody(BaseModel):
    ssid: str = ""
    security: str = "open"
    password: str = ""
    vlan: int = 0
    auth: str = "no-auth"
    enabled: bool = True


class ConfigText(BaseModel):
    text: str


class Scenario(BaseModel):
    version: int = 1
    devices: list[dict] = []
    links: list[dict] = []


class CaptureBody(BaseModel):
    port: int = 0
    start: bool = True


def _cfg_map(text: str):
    out = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key, value = s.split("=", 1)
        out[key.strip()] = value.strip()
    return out


def _parse_pc_config(body: PcConfig):
    """校验并规范化 PC 的 IPv4 配置；IP 留空表示清空地址。"""
    ip = body.ip.strip()
    mask = body.mask.strip() or "255.255.255.0"
    gateway = body.gateway.strip()
    dns1 = body.dns1.strip()
    dns2 = body.dns2.strip()
    try:
        netmask = str(ipaddress.IPv4Network(f"0.0.0.0/{mask}").netmask)
    except ValueError:
        raise HTTPException(400, "子网掩码格式不对")
    if ip:
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            raise HTTPException(400, "IP 地址格式不对")
        net = ipaddress.IPv4Network(f"{addr}/{netmask}", strict=False)
        if addr == net.network_address or addr == net.broadcast_address:
            raise HTTPException(400, "IP 不能是网络地址或广播地址")
        if gateway:
            try:
                gw = ipaddress.IPv4Address(gateway)
            except ValueError:
                raise HTTPException(400, "网关格式不对")
            if gw not in net:
                raise HTTPException(400, f"网关不在 {net} 里")
        for name, value in (("DNS1", dns1), ("DNS2", dns2)):
            if not value:
                continue
            try:
                ipaddress.IPv4Address(value)
            except ValueError:
                raise HTTPException(400, f"{name} 格式不对")
    elif gateway or dns1 or dns2:
        raise HTTPException(400, "先填 IP 再填网关 / DNS")
    return {"ip": ip, "mask": netmask, "gateway": gateway, "dns1": dns1, "dns2": dns2}


def _next_name(topo, dtype, icon=""):
    prefix = {"router": "R", "switch": "LSW", "pc": "PC", "cloud": "Cloud",
              "ap": "AP", "ac": "AC", "usg": "USG", "sta": "STA",
              "qemu_ne40e": "NE", "qemu_ce": "CE",
              "qemu_s5700": "SW"}.get(dtype, "D")
    if dtype == "router" and icon == "ar":
        prefix = "AR"
    elif dtype == "router" and icon == "ne":
        prefix = "NE"
    elif dtype == "pc":
        if icon == "pc_server":
            prefix = "PC-SERVER"
        elif icon == "pc_dual":
            prefix = "PC-DUAL"
        elif icon == "pc_client":
            prefix = "PC"
    used = {d["name"] for d in topo["devices"]}
    i = 1
    while f"{prefix}{i}" in used:
        i += 1
    return f"{prefix}{i}"


def _wire_and_apply(topo, started=None):
    drv.rewire(topo)
    for d in started or []:
        if pcish(d["type"]):
            drv.apply_pc_settings(d)


def _port_taken(topo, dev_id, port):
    for link in topo["links"]:
        if (link["a"] == dev_id and link["a_port"] == port) or (
            link["b"] == dev_id and link["b_port"] == port
        ):
            return True
    return False


@app.post("/api/devices/{dev_id}/capture")
def device_capture(dev_id: str, body: CaptureBody):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    if body.start:
        try:
            path = drv.start_capture(dev, body.port)
        except Exception as e:
            raise HTTPException(500, str(e))
        return {"ok": True, "start": True, "file": path.name}
    path = drv.stop_capture(dev_id, body.port)
    return {"ok": True, "start": False, "file": path.name if path else None}


class DeviceCapture(BaseModel):
    seconds: int = 5


class PcSettings(BaseModel):
    keys: dict = {}


@app.get("/api/devices/{dev_id}/settings")
def get_pc_settings(dev_id: str):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    return drv.pc_settings(dev)


@app.post("/api/devices/{dev_id}/settings")
def put_pc_settings(dev_id: str, body: PcSettings):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    applied = drv.save_pc_settings(dev, body.keys)
    store.save(topo)
    return {"ok": True, "applied": applied}


@app.get("/api/devices/{dev_id}/log")
def device_log(dev_id: str):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    return {"name": dev["name"], "text": drv.device_log(dev)}


@app.post("/api/devices/{dev_id}/capture-all")
def capture_all(dev_id: str, body: DeviceCapture):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    drv._topo = topo
    try:
        path = drv.capture_device(dev, body.seconds)
    except Exception as e:
        raise HTTPException(500, str(e))
    return {"ok": True, "file": path.name}


@app.get("/api/captures")
def list_captures():
    return drv.captures()


@app.get("/api/captures/{name}")
def download_capture(name: str):
    path = drv.capture_file(name)
    if not path:
        raise HTTPException(404, "抓包文件不存在")
    return FileResponse(path, media_type="application/octet-stream", filename=name)


@app.get("/api/state")
def state():
    topo = store.load()
    return {"topology": topo, "mode": drv.mode, "wiring": drv.wiring,
            "catalog": CATALOG, "status": drv.statuses(topo),
            "progress": drv.progress(),
            "wifi": drv.wifi(), "wifi_ssid": drv.wifi_ssid(),
            "wlan": drv.wlan_state(topo),
            "memory_budget": drv.budget_summary(topo),
            "cover_radius": AP_COVER_RADIUS}


@app.get("/api/devices/{dev_id}/ports")
def device_ports(dev_id: str):
    """端口列表：序号、接口名、真实 up/down、对端设备。"""
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    kind = CATALOG[dev["type"]]
    peers = {}
    for l in topo["links"]:
        if l["a"] == dev_id:
            peers[l["a_port"]] = next((d["name"] for d in topo["devices"] if d["id"] == l["b"]), "?")
        elif l["b"] == dev_id:
            peers[l["b_port"]] = next((d["name"] for d in topo["devices"] if d["id"] == l["a"]), "?")
    items = drv.ports(dev)
    style = drv.router_style(dev) if dev["type"] == "router" else ""
    for it in items:
        if dev["type"] == "router":
            base = {"ar": "GE0/0/", "ne": "GE0/7/"}.get(style, "GE3/0/")
            it["iface"] = base + str(it["port"])
        else:
            it["iface"] = if_name(dev["type"], it["port"])
        it["peer"] = peers.get(it["port"], "")
        it["linkable"] = not bool(CATALOG[dev["type"]].get("qemu"))
    # 带外管理口：只用于管理，不能拉数据线
    if dev["type"] == "switch":
        items.append({
            "port": len(items), "iface": "MEth0/0/0",
            "up": drv.status(dev) == "running", "state": "mgmt",
            "peer": "", "linkable": False,
        })
    elif dev["type"] == "router":
        mgmt = {"ar": "MEth0/0/0", "ne": "Eth0/0/0"}.get(style, "GE0/0/0")
        items.append({
            "port": len(items), "iface": mgmt,
            "up": drv.status(dev) == "running", "state": "mgmt",
            "peer": "", "linkable": False,
        })
    return {"name": dev["name"], "type": dev["type"], "ports": items}


@app.get("/api/cmdtree")
def cmdtree():
    """命令树自检：设备库 12 种类型 -> 树族 / 是否有树 / 控制台由谁提供。"""
    return cmdtree_status()


@app.get("/api/health")
def health():
    """每台设备的真实就绪状态（容器 / VRP / 端口数）。"""
    topo = store.load()
    items = [drv.health(d) for d in topo["devices"]]
    ready = sum(1 for i in items if i["ready"])
    return {"ready": ready, "total": len(items), "devices": items}


@app.get("/api/stats")
def stats():
    """每台设备的资源占用（内存 / CPU），以及合计与准入预算。"""
    topo = store.load()
    items = []
    total = 0
    for d in topo["devices"]:
        st = drv.stats(d)
        total += st["mem"]
        items.append({"name": d["name"], "type": d["type"],
                      "mem_mb": round(st["mem"] / 1048576, 1), "cpu": st["cpu"]})
    out = {"total_mb": round(total / 1048576, 1), "devices": items}
    out.update(drv.budget_summary(topo))
    return out


@app.get("/api/debug/relays")
def debug_relays():
    """调试用：看当前运行着哪些转发器和它们绑的接口。"""
    out = []
    for key, relay in list(drv._relays.items()):
        ifnames = getattr(relay, "ifnames", None)
        if ifnames is None:
            ifnames = sorted({p.get("stub") for p in relay.ports.values()
                              if p.get("stub")})
        out.append({
            "key": key,
            "ifnames": ifnames,
            "ports": {k: {"dev": v.get("dev"), "port": v.get("port"),
                          "vlans": sorted(v.get("vlans") or []),
                          "pvid": v.get("pvid"),
                          "tagged": sorted(v.get("tagged_vlans") or []),
                          "l3": (v.get("l3") or {}).get("ip"),
                          "stub": v.get("stub")}
                      for k, v in relay.ports.items()},
            "vifs": {d: {str(v): i["ip"] for v, i in m.items()}
                     for d, m in (getattr(relay, "vifs", {}) or {}).items()},
            "alive": bool(relay._thread and relay._thread.is_alive()),
            "stats": getattr(relay, "stats", {}),
            "mac": [{"vlan": v, "mac": m.hex() if isinstance(m, bytes) else m,
                     "key": k[0], "learn": relay.learn.get(k[0])}
                    for (v, m), k in list(getattr(relay, "mac", {}).items())[:20]],
        })
    return {"count": len(out), "relays": out}


@app.get("/api/selfcheck")
def selfcheck():
    return drv.selfcheck()


@app.post("/api/devices")
def add_device(body: NewDevice):
    if body.type not in CATALOG:
        raise HTTPException(400, "未知设备类型")
    topo = store.load()
    dev = {
        "id": uuid.uuid4().hex[:12],
        "type": body.type,
        "name": _next_name(topo, body.type, body.icon),
        "x": body.x,
        "y": body.y,
    }
    if body.icon:
        dev["icon"] = body.icon
    topo["devices"].append(dev)
    store.save(topo)
    return dev


@app.patch("/api/devices/{dev_id}")
def move_device(dev_id: str, body: MoveDevice):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    if body.name:
        name = body.name.strip()[:24]
        if not name:
            raise HTTPException(400, "名称不能为空")
        if any(d["id"] != dev_id and d["name"] == name for d in topo["devices"]):
            raise HTTPException(400, f"名称 {name} 已存在")
        dev["name"] = name
    if body.x is not None:
        dev["x"] = body.x
    if body.y is not None:
        dev["y"] = body.y
    store.save(topo)
    if dev["type"] in ("ap", "sta"):
        # AP/STA 移动会改变无线关联范围，重建转发
        try:
            drv.rewire(topo)
        except Exception:
            pass
    return dev


@app.delete("/api/devices/{dev_id}")
def del_device(dev_id: str):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    by_id = {d["id"]: d for d in topo["devices"]}
    for l in topo["links"]:
        if l["a"] != dev_id and l["b"] != dev_id:
            continue
        other = l["b"] if l["a"] == dev_id else l["a"]
        my_port = l["a_port"] if l["a"] == dev_id else l["b_port"]
        other_port = l["b_port"] if l["a"] == dev_id else l["a_port"]
        if other in by_id:
            drv.disconnect(dev, my_port, by_id[other], other_port)
    drv.remove(dev)
    topo["devices"] = [d for d in topo["devices"] if d["id"] != dev_id]
    topo["links"] = [l for l in topo["links"] if l["a"] != dev_id and l["b"] != dev_id]
    store.save(topo)
    # 删掉交换机或它的连线后，交换网段要整段重算
    try:
        drv.rewire(topo)
    except Exception as e:
        print(f"[del_device] rewire 失败: {e}")
    return {"ok": True}


@app.post("/api/devices/{dev_id}/start")
def start_device(dev_id: str):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    with START_LOCK:
        if drv.status(dev) != "running":
            denial = drv.check_budget(dev, topo)
            if denial:
                raise HTTPException(409, "%s: %s" % (denial["code"], denial["message"]))
        try:
            drv.start(dev, topo=topo)
        except Exception as e:
            raise HTTPException(500, str(e))
        _wire_and_apply(topo, [dev])
    return {"ok": True, "status": drv.status(dev)}


@app.post("/api/start-all")
def start_all():
    topo = store.load()
    errors = []
    started = []
    # 先做内存准入检查（含本次排队设备），再批量建容器、建端口、插线、放行 VRP。
    with START_LOCK:
        allowed = []
        run_budget = drv.budget_usage_mb(topo)
        for d in topo["devices"]:
            if drv.status(d) == "running":
                continue
            denial = drv.check_budget(d, topo, pending_devices=allowed)
            if denial:
                errors.append("%s: %s" % (d["name"], denial["message"]))
                drv._set_progress(d["id"], 100)
                continue
            allowed.append(d)
        for d in allowed:
            try:
                drv.start(d, topo=topo, defer_release=True)
                started.append(d)
            except Exception as e:
                errors.append(f"{d['name']}: {e}")
                drv._set_progress(d["id"], 100)
        _wire_and_apply(topo, started)
        for d in started:
            try:
                drv.release(d)
                if d.get("type") == "router":
                    drv._watch_ready(d)
            except Exception as e:
                errors.append(f"{d['name']}: {e}")
                drv._set_progress(d["id"], 100)
        return {"ok": not errors, "errors": errors,
                "status": drv.statuses(topo),
                "memory_budget": drv.budget_summary(topo)}


@app.post("/api/devices/{dev_id}/reset")
def reset_device(dev_id: str):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    with START_LOCK:
        denial = drv.check_budget(dev, topo)
        if denial:
            raise HTTPException(409, "%s: %s" % (denial["code"], denial["message"]))
        drv.reset(dev)
        try:
            drv.start(dev, topo=topo)
        except Exception as e:
            raise HTTPException(500, str(e))
        _wire_and_apply(topo, [dev])
    return {"ok": True, "status": drv.status(dev)}


@app.post("/api/devices/{dev_id}/stop")
def stop_device(dev_id: str):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    drv.stop(dev)
    try:
        drv.rewire(topo)
    except Exception as e:
        print(f"[stop] rewire 失败: {e}")
    return {"ok": True}


@app.post("/api/stop-all")
def stop_all():
    topo = store.load()
    drv.stop_all(topo)
    try:
        drv.rewire(topo)
    except Exception as e:
        print(f"[stop-all] rewire 失败: {e}")
    return {"ok": True, "status": drv.statuses(topo)}


@app.post("/api/devices/{dev_id}/pc-config")
def set_pc_config(dev_id: str, body: PcConfig):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    if not pcish(dev["type"]):
        raise HTTPException(400, "只有终端类设备支持 IP 配置")
    cfg = _parse_pc_config(body)
    dev["pc"] = cfg
    store.save(topo)
    drv.write_pc_config(dev, cfg)
    applied = drv.apply_pc_settings(dev) if drv.status(dev) == "running" else False
    return {"ok": True, "pc": cfg, "applied": applied}


@app.post("/api/devices/{dev_id}/wifi")
def set_wifi(dev_id: str, body: WifiBody):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    if dev["type"] != "sta":
        raise HTTPException(400, "只有 STA 支持无线连接")
    if body.ap:
        ap = next((d for d in topo["devices"] if d["id"] == body.ap), None)
        if not ap or ap["type"] != "ap":
            raise HTTPException(400, "目标不是 AP")
        dist = ((ap.get("x", 0) - dev.get("x", 0)) ** 2
                + (ap.get("y", 0) - dev.get("y", 0)) ** 2) ** 0.5
        if dist > AP_COVER_RADIUS:
            raise HTTPException(
                400, f"AP 超出覆盖范围（{AP_COVER_RADIUS}px）")
        drv.rewire(topo)
        ast = drv.ap_state(body.ap)
        if ast.get("state") not in ("up", "fat"):
            raise HTTPException(
                400, f"{ap['name']} 还没上线：{ast.get('reason') or 'AC 未管理'}")
        dev["wifi_ssid"] = ast.get("ssid") or ""
    dev["wifi"] = body.ap
    store.save(topo)
    drv.rewire(topo)
    return {"ok": True, "wifi": drv.wifi(),
            "wifi_ssid": dev.get("wifi_ssid", ""),
            "wlan": drv.wlan_state(topo)}


@app.post("/api/devices/{dev_id}/wlan")
def set_wlan(dev_id: str, body: WlanBody):
    topo = store.load()
    ac = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not ac:
        raise HTTPException(404, "设备不存在")
    if ac["type"] != "ac":
        raise HTTPException(400, "这台设备不是 AC")
    cfg = drv.save_wlan(ac, body.model_dump())
    drv.rewire(topo)
    return {"ok": True, "ssid": cfg.ssid, "vlan": cfg.vlan,
            "wlan": drv.wlan_state(topo)}


@app.get("/api/devices/{dev_id}/wlan")
def get_wlan(dev_id: str):
    topo = store.load()
    ac = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not ac or ac["type"] != "ac":
        raise HTTPException(404, "不是 AC")
    cfg = drv._wlan_cfg(ac)
    return {"name": ac["name"], "ssid": cfg.ssid, "security": cfg.security,
            "password": cfg.password, "vlan": cfg.vlan, "auth": cfg.auth,
            "enabled": cfg.enabled, "text": cfg.text(),
            "wlan": drv.wlan_state(topo)}


@app.get("/api/devices/{dev_id}/config")
def get_config(dev_id: str):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    return {"name": dev["name"], "type": dev["type"], "text": drv.read_config(dev)}


@app.post("/api/devices/{dev_id}/config")
def put_config(dev_id: str, body: ConfigText):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    if not dev:
        raise HTTPException(404, "设备不存在")
    if len(body.text) > 2_000_000:
        raise HTTPException(400, "配置文件太大（上限 2MB）")
    was_running = drv.status(dev) == "running"
    drv.write_config(dev, body.text)
    if dev["type"] == "router" and was_running:
        drv.stop(dev)
        try:
            drv.start(dev)
        except Exception as e:
            raise HTTPException(500, f"配置已保存，但重启失败：{e}")
        _wire_and_apply(topo, [dev])
        return {"ok": True, "restarted": True, "status": drv.status(dev)}
    if pcish(dev["type"]):
        m = _cfg_map(body.text)
        if "ipv4.config.ip" in m:
            dev["pc"] = {
                "ip": m.get("ipv4.config.ip", ""),
                "mask": m.get("ipv4.config.ipmask", "255.255.255.0"),
                "gateway": m.get("ipv4.config.gateway", ""),
                "dns1": m.get("ipv4.config.dns1", ""),
                "dns2": m.get("ipv4.config.dns2", ""),
            }
            store.save(topo)
    applied = drv.apply_pc_settings(dev) if was_running and pcish(dev["type"]) else False
    return {"ok": True, "restarted": False, "applied": applied}


@app.post("/api/links")
def add_link(body: NewLink):
    topo = store.load()
    by_id = {d["id"]: d for d in topo["devices"]}
    a, b = by_id.get(body.a), by_id.get(body.b)
    if not a or not b:
        raise HTTPException(404, "设备不存在")
    if body.a == body.b:
        raise HTTPException(400, "不能连自己")
    if CATALOG[a["type"]].get("qemu") or CATALOG[b["type"]].get("qemu"):
        raise HTTPException(
            400, "真实镜像设备的数据面连线尚未接入（本轮仅支持启停、内存准入与资源统计）")
    a_port, b_port = body.a_port, body.b_port
    # -1 = 自动选第一个空闲端口（桌面端点两下就连线，不用先选端口）
    for dev, port, side in ((a, a_port, "a"), (b, b_port, "b")):
        if port < 0:
            free = [p for p in range(CATALOG[dev["type"]]["ports"])
                    if not _port_taken(topo, dev["id"], p)]
            if not free:
                raise HTTPException(400, f"{dev['name']} 没有空闲端口")
            port = free[0]
        if not port < CATALOG[dev["type"]]["ports"]:
            raise HTTPException(400, f"{dev['name']} 端口超出范围")
        if _port_taken(topo, dev["id"], port):
            raise HTTPException(400, f"{dev['name']} 端口 {port} 已被占用")
        if side == "a":
            a_port = port
        else:
            b_port = port
    link = {"id": uuid.uuid4().hex[:12], "a": body.a, "a_port": a_port,
            "b": body.b, "b_port": b_port}
    topo["links"].append(link)
    store.save(topo)
    # VRP 只在启动时枚举一次端口，运行中的设备改了连线需要重启才认
    need_restart = []
    if drv.status(a) == "running" and drv.status(b) == "running":
        try:
            if drv._host_only(a) or drv._host_only(b):
                drv.rewire(topo)
            else:
                drv.connect(a, a_port, b, b_port, link["id"])
        except Exception as e:
            raise HTTPException(500, f"连线已保存，但 veth 创建失败：{e}")
        # PC 的 eth0 是连线时才建的，配置要等接口出现后再应用
        for dev in (a, b):
            if pcish(dev["type"]):
                drv.apply_pc_settings(dev)
        need_restart = [d["name"] for d in (a, b) if d["type"] == "router"]
    return {**link, "restart_needed": need_restart}


@app.get("/api/scenario/export")
def export_scenario():
    """把整个拓扑和各设备的启动配置打包成一个场景文件。"""
    topo = store.load()
    devices = []
    for d in topo["devices"]:
        item = dict(d)
        item["config"] = drv.read_config(d)
        devices.append(item)
    return {"version": 1, "devices": devices, "links": topo["links"]}


@app.post("/api/scenario/import")
def import_scenario(body: Scenario):
    """用场景文件替换当前拓扑；先完整校验，失败不破坏现有拓扑。"""
    if body.version != 1:
        raise HTTPException(400, "不支持的场景版本")

    devices, configs, seen_ids, seen_names = [], {}, set(), set()
    for raw in body.devices:
        dtype = raw.get("type")
        if dtype not in CATALOG:
            raise HTTPException(400, f"未知设备类型 {dtype}")
        dev_id = str(raw.get("id") or uuid.uuid4().hex[:12])[:24]
        name = str(raw.get("name") or dtype)[:24]
        if not name or dev_id in seen_ids or name in seen_names:
            raise HTTPException(400, f"设备 id 或名称重复：{name}")
        seen_ids.add(dev_id)
        seen_names.add(name)
        dev = {
            "id": dev_id,
            "type": dtype,
            "name": name,
            "x": float(raw.get("x", 120)),
            "y": float(raw.get("y", 120)),
        }
        if isinstance(raw.get("pc"), dict):
            dev["pc"] = raw["pc"]
        if raw.get("model"):
            # 导入 .topo 时保留原型号（AR1220 等），导出时写回去
            dev["model"] = str(raw["model"])[:32]
        devices.append(dev)
        configs[dev_id] = str(raw.get("config") or "#\n")

    by_id = {d["id"]: d for d in devices}
    taken, links = set(), []
    for raw in body.links:
        a, b = by_id.get(str(raw.get("a"))), by_id.get(str(raw.get("b")))
        if not a or not b:
            raise HTTPException(400, "场景连线引用了不存在的设备")
        if CATALOG[a["type"]].get("qemu") or CATALOG[b["type"]].get("qemu"):
            raise HTTPException(
                400, "场景包含真实镜像设备连线；真实镜像数据面尚未接入")
        ap, bp = int(raw.get("a_port", -1)), int(raw.get("b_port", -1))
        for dev, port in ((a, ap), (b, bp)):
            if not 0 <= port < CATALOG[dev["type"]]["ports"]:
                raise HTTPException(400, f"{dev['name']} 端口超出范围")
            if (dev["id"], port) in taken:
                raise HTTPException(400, f"{dev['name']} 端口 {port} 被重复占用")
            taken.add((dev["id"], port))
        links.append({
            "id": uuid.uuid4().hex[:12],
            "a": a["id"], "a_port": ap, "b": b["id"], "b_port": bp,
        })

    # 校验通过后才落地：删旧容器、写新配置、保存拓扑
    for d in store.load()["devices"]:
        drv.stop(d)
        drv.remove(d)
    for dev in devices:
        drv.write_config(dev, configs[dev["id"]])
    store.save({"devices": devices, "links": links})
    return {"ok": True, "devices": len(devices), "links": len(links)}


@app.delete("/api/links/{link_id}")
def del_link(link_id: str):
    topo = store.load()
    link = next((l for l in topo["links"] if l["id"] == link_id), None)
    need_restart = []
    if link:
        by_id = {d["id"]: d for d in topo["devices"]}
        a, b = by_id.get(link["a"]), by_id.get(link["b"])
        if a and b:
            if drv._host_only(a) or drv._host_only(b):
                rest = {"devices": topo["devices"],
                        "links": [x for x in topo["links"] if x["id"] != link_id]}
                drv.rewire(rest)
            else:
                drv.disconnect(a, link["a_port"], b, link["b_port"], link["id"])
            need_restart = [d["name"] for d in (a, b)
                            if d["type"] == "router" and drv.status(d) == "running"]
    topo["links"] = [l for l in topo["links"] if l["id"] != link_id]
    store.save(topo)
    return {"ok": True, "restart_needed": need_restart}


@app.websocket("/ws/console/{dev_id}")
async def ws_console(ws: WebSocket, dev_id: str):
    topo = store.load()
    dev = next((d for d in topo["devices"] if d["id"] == dev_id), None)
    await ws.accept()
    if not dev:
        await ws.send_text("[error] 设备不存在\r\n")
        await ws.close()
        return
    try:
        await drv.console(ws, dev)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        import traceback
        traceback.print_exc()
        try:
            await ws.send_text(json.dumps({"t": "o", "d": f"\r\n[error] {e}\r\n"}))
        except Exception:
            pass


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")
