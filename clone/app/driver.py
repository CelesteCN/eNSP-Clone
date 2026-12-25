"""Docker 编排：起设备容器、veth 连线、真实 CLI 控制台。

从 eNSP Pro 原机脚本还原的启动链：
  容器 entrypoint /init.sh
    → 拷 /home/vrpfile.ini 到 VRP 数据目录
    → nohup ./start_svrp.sh router1   （VRP 监听 20000）
    → 等 20000 后启动 ./time_client_start s （控制台网关，监听 20200）
  控制台：
    docker exec -it -u ftpvrpv8 <容器> /opt/svrp/bin/time_client_tcp 1
  即连接 127.0.0.1:20200，而不是容器 bash。

端口对应（镜像内 board_cfg.xml）：
  mmb 1-17: GE0/0/0  → eth0（管理口，拓扑不用）
  lc  1-3 : GE3/0/0..9 → eth1..eth10（拓扑端口 0..9）

Linux 主机上以 root 运行；Windows 无 Docker 时进入 demo 模式。
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import io
import json
import os
import platform
import select
import shutil
import socket
import struct
import subprocess
import tarfile
import threading
from concurrent.futures import ThreadPoolExecutor
import time
from pathlib import Path

from . import store
from . import qemu_runtime
from .catalog import AP_COVER_RADIUS, CATALOG, if_name, pcish
from .cmdtree_svc import SoftCLI, model_for
from .vswitch import (SwitchCLI, SwitchConfig, VlanRelay, compute_stp,
                      DEFAULT_PATH_COST)
from .wlan import AcCLI, DEFAULT_SSID, WlanConfig

try:
    import docker
except ImportError:  # pragma: no cover
    docker = None

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("ENS_CLONE_DATA", str(ROOT / "data")))
VOLUMES = DATA_DIR / "volumes"
CAPTURE_DIR = DATA_DIR / "captures"
SWITCH_DIR = DATA_DIR / "switches"
WLAN_DIR = DATA_DIR / "wlan"
LEASE_FILE = DATA_DIR / "dhcp.json"
ROAM_FILE = DATA_DIR / "roam.json"
POWER_FILE = DATA_DIR / "power.json"

VRP_PORT_HEX = "4E20"       # VRP 自己的 CLI 服务，20000
CONSOLE_PORT_HEX = "4EE8"   # time_client_start 网关，20200（time_client_tcp 1 连这里）

# eNSP Pro 在起 VRP 前会给 eth0 配一个临时地址，start_svrp.sh 要靠它算组播域
# 并执行 `route add 225.x.x.x dev eth0`；没有 eth0 这一步失败，VRP 不会启动。
MGMT_IP = "172.17.0.10"

# VRP 的启动配置；路由器这份在容器层里，PC 这份直接在卷里
ROUTER_CFG = "/opt/svrp/router1/1-17/vrpv8/home/1.cfg"
PC_CFG = "/opt/vrpv8/home/1.cfg"

# 先把容器挂住，等宿主机把 eth0 建好、写入 .ensp_ready 后再跑 /init.sh。
# 镜像里只有 ifconfig，没有 ip，无法在容器内自己创建接口。
HOLD_ENTRYPOINT = [
    "/bin/bash", "-c",
    "while [ ! -e /home/.ensp_ready ]; do sleep 0.1; done; "
    "rm -f /home/.ensp_ready; exec /init.sh",
]

# WSL 里丢干净页缓存：只回收容器镜像/日志缓存，不动运行中的 VRP 进程。
# 启动 svrp 后每台容器会留下约 0.8-0.9 GB 可回收的 file cache；
# 不主动丢，Windows 任务管理器里的 vmmemWSL 会一直显示 4 GB 以上。
CACHE_TRIM_PATH = "/proc/sys/vm/drop_caches"
CACHE_TRIM_MIN_INTERVAL = 5.0

VRPFILE = """[startup config information]
startup file = "1.cfg"
next startup file = "1.cfg"

[startup paf information]
startup paf file = ""
next startup paf file = ""

[startup license information]
startup license file = ""
next startup license file = ""

[startup mode information]
startup mode = "data"
next startup mode = "data"
"""

# 新路由器的初始配置：固定 sysname。undo pnp enable 只写在这里不够，
# VRP 的 PnP 初始化会把它盖掉，真正的关闭由 _pnp_off() 在启动完成后补发。
ROUTER_DEFAULT_CFG = """#
sysname HUAWEI
#
undo pnp enable
#
return
"""

# VRP 的 PSP 默认要求每个端口收到邻居的 0x0707 保活帧才把端口判为 up。
# 真实交换机不是这样：有载波就算 up。PC/STA 镜像和跨版本设备都不发这种帧，
# 于是端口永远 Physical down、路由不生效。这里把线卡的 isKeepalive 关掉，
# 端口状态改为只看载波（载波由驱动的 veth up/down 控制，等价于插拔网线）。
# 必须在 VRP 启动前改，PSP 只在启动时读这份配置。
KEEPALIVE_CFGS = (
    "/opt/svrp/router1/1-3/board_cfg.xml",
)


class _PyCapture:
    """没有 tcpdump 时的兜底抓包：AF_PACKET 直接收帧写标准 pcap。

    接口选不中、tcpdump 被卸掉、或者容器宿主只给了 python 都能用。
    """

    SNAPLEN = 262144
    LINKTYPE_ETHERNET = 1

    def __init__(self, iface, path):
        self.path = Path(path)
        self.iface = iface
        self._stop = threading.Event()
        self._thread = None
        self._sock = None
        self.count = 0

    def start(self):
        if not hasattr(socket, "AF_PACKET"):
            raise RuntimeError("本系统不支持 AF_PACKET 抓包")
        self._sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW,
                                   socket.htons(0x0003))
        self._sock.bind((self.iface, 0))
        self._sock.settimeout(0.3)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self.path

    def _run(self):
        with open(self.path, "wb", buffering=0) as f:
            f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0,
                                self.SNAPLEN, self.LINKTYPE_ETHERNET))
            while not self._stop.is_set():
                try:
                    data = self._sock.recv(self.SNAPLEN)
                except socket.timeout:
                    continue
                except OSError:
                    break
                ts = time.time()
                f.write(struct.pack("<IIII", int(ts), int((ts % 1) * 1e6),
                                    len(data), len(data)))
                f.write(data)
                self.count += 1

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
        return self.path

    def poll(self):
        return None if not self._stop.is_set() else 0

    def terminate(self):
        self.stop()

    def wait(self, timeout=None):
        if self._thread:
            self._thread.join(timeout=timeout)
        return 0

    def kill(self):
        self.stop()



def _l4_fix(frame):
    """给 IPv4 的 TCP/UDP 重算校验和。

    veth 的校验和卸载会让 AF_PACKET 抓到「半成品」帧（TCP 校验和是占位值），
    原样转发到另一条 veth 后对端会丢弃。这里统一重算，顺带兼容 NAT 改地址。
    """
    try:
        if len(frame) < 34:
            return frame
        et = (frame[12] << 8) | frame[13]
        off = 14
        if et == 0x8100:                     # VLAN
            et = (frame[16] << 8) | frame[17]
            off = 18
        if et != 0x0800:                     # 只处理 IPv4
            return frame
        ip = frame[off:]
        ihl = (ip[0] & 0x0F) * 4
        proto = ip[9]
        if proto not in (6, 17):             # TCP / UDP
            return frame
        frag = (ip[6] << 8) | ip[7]
        if frag & 0x1FFF:                    # 分片不处理
            return frame
        total = (ip[2] << 8) | ip[3]
        if total < ihl + 8 or total > len(ip):
            return frame
        src, dst = ip[12:16], ip[16:20]
        seg = bytearray(ip[ihl:total])
        if proto == 6:
            if len(seg) < 20:
                return frame
            seg[16:18] = b"\x00\x00"
        else:
            if len(seg) < 8:
                return frame
            seg[6:8] = b"\x00\x00"
        pseudo = src + dst + bytes((0, proto)) + len(seg).to_bytes(2, "big")
        data = pseudo + bytes(seg)
        if len(data) % 2:
            data += b"\x00"
        acc = 0
        for i in range(0, len(data), 2):
            acc += (data[i] << 8) | data[i + 1]
        while acc >> 16:
            acc = (acc & 0xFFFF) + (acc >> 16)
        csum = (~acc) & 0xFFFF
        if csum == 0:
            csum = 0xFFFF
        pos = off + ihl + (16 if proto == 6 else 6)
        b = bytearray(frame)
        b[pos:pos + 2] = csum.to_bytes(2, "big")
        return bytes(b)
    except Exception:
        return frame

class _LinkRelay:
    """用户态二层交换机：把一条连线的两个端口的宿主机 stub 对拷。

    WSL 内核没有 bridge 模块，所以不做内核桥接；这里用 AF_PACKET 把一端的
    帧原样发到另一端。连线的通断就是转发线程的启停，等价于插拔网线。
    """

    def __init__(self, ifnames, name="link"):
        self.ifnames = ifnames
        self.name = name
        self._stop = threading.Event()
        self._socks = []
        self._lock = threading.Lock()
        self._thread = None
        self.stats = {"in": 0, "out": 0, "err": 0, "last_err": ""}

    def attach(self, ifname):
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
        s.bind((ifname, 0))
        s.setblocking(False)
        with self._lock:
            self._socks.append(s)

    def detach(self, ifname):
        with self._lock:
            for s in list(self._socks):
                try:
                    if s.getsockname()[0] == ifname:
                        self._socks.remove(s)
                        s.close()
                except OSError:
                    pass

    def start(self):
        for name in self.ifnames:
            self.attach(name)
        self._thread = threading.Thread(
            target=self._run, name=f"relay-{self.name}", daemon=True
        )
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select(self._socks, [], [], 0.5)
            except (OSError, ValueError):
                break
            with self._lock:
                socks = list(self._socks)
            for src in ready:
                try:
                    frame = src.recv(65535)
                except OSError:
                    continue
                self.stats["in"] += 1
                frame = _l4_fix(frame)
                for dst in socks:
                    if dst is src:
                        continue
                    try:
                        dst.send(frame)
                        self.stats["out"] += 1
                    except OSError as e:
                        self.stats["err"] += 1
                        self.stats["last_err"] = str(e)

    def stop(self):
        self._stop.set()
        for s in self._socks:
            try:
                s.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)


def ap_mac(dev_id):
    """AP 的 MAC：按设备 id 固定，AC 上离线导入时用的就是它。"""
    h = hashlib.md5(("ap" + str(dev_id)).encode()).digest()
    s = bytes([0x00, 0xe0, 0xfc, h[0], h[1], h[2]]).hex().upper()
    return f"{s[0:4]}-{s[4:8]}-{s[8:12]}"


def _wlan_hwaddr(dev_id):
    h = hashlib.md5(("ac" + str(dev_id)).encode()).digest()
    return "fa:cf:%02x:%02x:%02x:%02x" % (h[0] & 0x7f, h[1], h[2], h[3])


class Driver:
    def __init__(self):
        self.client = None
        self.demo = os.getenv("ENS_CLONE_DEMO") == "1" or docker is None
        self.docker_error = "" if docker is not None else "未安装 docker Python 包"
        self._state = {}
        self._captures = {}
        self._relays = {}
        self._seg_devs = {}
        self._wifi = {}
        self._switch = {}
        self._wlan = {}
        self._cli_history = {}
        self._aps = {}
        # rewire 期间对外仍返回上一份完整状态，避免界面看到空表：
        # 重算会先清空 _aps/_wifi 再逐个填回，耗时 1-2 秒，桌面端每 200ms
        # 拉一次 /api/state，正好会看见 AP 光圈和 STA 虚线闪一下。
        self._rewiring = False
        self._wifi_snapshot = None
        self._ssid_snapshot = None
        self._wlan_snapshot = None
        self._wifi_ssid = {}
        self._power = self._load_power()
        self._topo = None
        self._relay_by_dev = {}
        self._progress = {}
        self._linked = {}
        self._pnp_pending = set()
        self._qemu = qemu_runtime.QemuManager(DATA_DIR)
        if not self.demo:
            try:
                c = docker.from_env()
                c.ping()
                self.client = c
            except Exception as e:
                self.client = None
                self.demo = True
                self.docker_error = str(e)

    # ---------- 基础 ----------
    def _ensure_client(self):
        """Docker 可能比后端晚启动：用到时再试，别把「没客户端」永久缓存下来。"""
        if self.client is not None:
            return self.client
        if os.getenv("ENS_CLONE_DEMO") == "1" or docker is None:
            return None
        try:
            c = docker.from_env()
            c.ping()
            self.client = c
            self.demo = False
            self.docker_error = ""
        except Exception as e:
            self.client = None
            self.demo = True
            self.docker_error = str(e)
        return self.client

    @property
    def mode(self):
        return "docker" if self.client else "demo"

    @property
    def wiring(self):
        """veth 连线需要 Linux 宿主机上的 ip / nsenter。"""
        return bool(
            self.client
            and platform.system() == "Linux"
            and hasattr(os, "geteuid")
            and os.geteuid() == 0
            and shutil.which("ip")
            and shutil.which("nsenter")
        )

    def selfcheck(self):
        checks = []

        def add(name, ok, detail=""):
            checks.append({"name": name, "ok": bool(ok), "detail": detail})

        add("操作系统", platform.system() == "Linux", platform.platform())
        add(
            "root 权限",
            hasattr(os, "geteuid") and os.geteuid() == 0,
            "需要 root 才能 nsenter 进容器 netns" if not (hasattr(os, "geteuid") and os.geteuid() == 0) else "",
        )
        add("ip 命令", shutil.which("ip") is not None, shutil.which("ip") or "未找到")
        add("nsenter 命令", shutil.which("nsenter") is not None, shutil.which("nsenter") or "未找到")

        if self.client:
            try:
                add("Docker", True, self.client.version().get("Version", ""))
            except Exception as e:
                add("Docker", False, str(e))
            for cfg in CATALOG.values():
                image = cfg["image"]
                if not image:
                    # 交换机/云/AP/AC/USG 的 host-only 占位设备不需要 Docker 镜像
                    continue
                try:
                    self.client.images.get(image)
                    add("镜像 " + image, True)
                except Exception:
                    add("镜像 " + image, False, "未加载")
        else:
            add("Docker", False, self.docker_error or "未连接 Docker")

        try:
            total_mb = self.wsl_mem_total_mb()
            budget_mb = self.memory_budget_mb()
            add("内存预算", budget_mb > 0,
                "WSL MemTotal=%d MB，设备预算=%d MB" % (total_mb, budget_mb)
                if budget_mb > 0 else "设备内存预算为 0，无法启动容器设备")
        except Exception as e:
            add("内存预算", False, str(e))

        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            probe = DATA_DIR / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            add("数据目录", True, str(DATA_DIR))
        except Exception as e:
            add("数据目录", False, str(e))

        return {"ok": all(c["ok"] for c in checks), "checks": checks}

    def _name(self, dev_id):
        return "ensp_" + dev_id[:10]

    def _image(self, dev):
        return CATALOG[dev["type"]]["image"]

    @staticmethod
    def _host_only(dev):
        return bool(CATALOG.get(dev["type"], {}).get("host_only"))

    @staticmethod
    def _is_qemu(dev):
        return bool(CATALOG.get((dev or {}).get("type"), {}).get("qemu"))

    def _load_power(self):
        try:
            data = json.loads(POWER_FILE.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items()}
        except Exception:
            return {}

    def _save_power(self):
        try:
            POWER_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = POWER_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._power, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(POWER_FILE)
        except Exception as e:
            print(f"[power] 保存失败: {e}")

    def power(self, dev):
        return self._power.get(dev["id"], "stopped")

    def status(self, dev):
        if self._is_qemu(dev):
            return self._qemu.status(dev)
        if self._host_only(dev):
            return self._power.get(dev["id"], "stopped")
        if self._ensure_client() is None:
            return self._state.get(dev["id"], "stopped")
        try:
            c = self.client.containers.get(self._name(dev["id"]))
            return "running" if c.status == "running" else "stopped"
        except Exception:
            return "stopped"

    # ---------- 设备内存预算与准入控制 ----------
    def wsl_mem_total_mb(self):
        """读取 WSL 内 MemTotal（MiB），读不到返回 0。"""
        try:
            with open("/proc/meminfo", encoding="ascii") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) // 1024
        except Exception:
            pass
        return 0

    def memory_budget_mb(self):
        """总设备预算 = WSL 内存 - 运行时预留；可用环境变量显式覆盖。"""
        raw = (os.getenv("ENS_CLONE_DEVICE_BUDGET_MB") or "").strip()
        if raw:
            try:
                return max(0, int(raw))
            except ValueError:
                pass
        total = self.wsl_mem_total_mb()
        if total <= 0:
            return 6144
        reserve = 1536
        rraw = (os.getenv("ENS_CLONE_RUNTIME_RESERVE_MB") or "").strip()
        if rraw:
            try:
                reserve = max(0, int(rraw))
            except ValueError:
                pass
        return max(0, total - reserve)

    def device_budget_mb(self, dev):
        cfg = CATALOG.get((dev or {}).get("type"), {})
        try:
            return max(0, int(cfg.get("mem_budget_mb") or 0))
        except Exception:
            return 0

    def budget_usage_mb(self, topo, pending_devices=None, exclude_ids=None):
        excl = set(exclude_ids or ())
        total = 0
        for d in (topo or {}).get("devices", []):
            if d.get("id") in excl:
                continue
            if self.status(d) in ("running", "starting"):
                total += self.device_budget_mb(d)
        for d in pending_devices or []:
            if d.get("id") not in excl:
                total += self.device_budget_mb(d)
        return total

    def budget_summary(self, topo):
        return {
            "wsl_mem_total_mb": self.wsl_mem_total_mb(),
            "device_budget_mb": self.memory_budget_mb(),
            "reserved_budget_mb": self.budget_usage_mb(topo),
        }

    def check_budget(self, dev, topo, pending_devices=None):
        """返回 None 表示可启动；否则返回包含中文说明与数值的拒绝对象。"""
        need = self.device_budget_mb(dev)
        if need <= 0:
            return None
        budget = self.memory_budget_mb()
        used = self.budget_usage_mb(topo, pending_devices=pending_devices,
                                    exclude_ids=[dev.get("id")])
        avail = max(0, budget - used)
        if need > avail:
            name = dev.get("name") or dev.get("id") or "设备"
            msg = ("设备内存预算不足：%s 需要 %d MB，当前可用 %d MB"
                   "（设备总预算 %d MB，已预留 %d MB）。请先停止其他设备或降低并发设备数量。"
                   % (name, need, avail, budget, used))
            return {"code": "INSUFFICIENT_MEMORY_BUDGET", "message": msg,
                    "device": name, "need_mb": need, "avail_mb": avail,
                    "budget_mb": budget, "used_mb": used}
        return None

    def health(self, dev, topology=None):
        """设备真实状态：容器在不在、VRP 起来没有、端口 up 了几个。

        桌面端用它显示「启动中 / 已就绪」，而不是容器一起来就标绿。
        """
        if self._is_qemu(dev):
            return self._qemu.health(dev)
        out = {"id": dev["id"], "name": dev["name"], "type": dev["type"],
               "container": "none", "vrp": False, "ready": False, "ports": 0}
        if self._host_only(dev):
            running = self.status(dev) == "running"
            out.update(container="host", vrp=running, ready=running,
                       ports=CATALOG[dev["type"]]["ports"])
            return out
        if self._ensure_client() is None:
            out.update(container="demo", vrp=True, ready=True)
            return out
        try:
            ctr = self.client.containers.get(self._name(dev["id"]))
        except Exception:
            return out
        out["container"] = ctr.status
        if ctr.status != "running":
            return out
        if dev["type"] == "router":
            out["vrp"] = self._port_listening(ctr, CONSOLE_PORT_HEX)
            out["ready"] = out["vrp"]
            try:
                pid = int(ctr.attrs.get("State", {}).get("Pid") or 0)
                if pid:
                    out["ports"] = sum(
                        1 for p in range(CATALOG["router"]["ports"])
                        if self._if_exists(pid, self._eth(dev, p)))
            except Exception:
                pass
        else:
            out["vrp"] = True
            out["ready"] = True
            out["ports"] = CATALOG[dev["type"]]["ports"]
        return out

    def stats(self, dev):
        """容器资源占用（一次查询，别高频调）。"""
        if self._is_qemu(dev):
            return self._qemu.stats(dev)
        out = {"mem": 0, "cpu": 0.0}
        if self._host_only(dev) or self.client is None:
            return out
        try:
            ctr = self.client.containers.get(self._name(dev["id"]))
            if ctr.status != "running":
                return out
            st = ctr.stats(stream=False)
            ms = st.get("memory_stats") or {}
            mem = ms.get("usage") or 0
            # docker 的 usage 含 page cache，减掉才接近真实占用
            cache = ms.get("stats", {}).get("inactive_file") or 0
            out["mem"] = int(max(mem - cache, 0))
            cpu = 0.0
            try:
                cd = st.get("cpu_stats", {})
                pd = st.get("precpu_stats", {})
                cpu_delta = cd["cpu_usage"]["total_usage"] - pd["cpu_usage"]["total_usage"]
                sys_delta = cd["system_cpu_usage"] - pd.get("system_cpu_usage", 0)
                cpus = cd.get("online_cpus") or 1
                if sys_delta > 0:
                    cpu = cpu_delta / sys_delta * cpus * 100
            except Exception:
                pass
            out["cpu"] = round(cpu, 1)
        except Exception:
            pass
        return out

    def ports(self, dev):
        """每个端口的真实链路状态：容器内 ethN 是否有载波。

        VRP 自己的接口状态只在启动时枚举一次，这里读的是内核真实状态，
        用来在界面上显示端口的 up/down。
        """
        count = CATALOG[dev["type"]]["ports"]
        out = [{"port": p, "up": False, "state": "down"} for p in range(count)]
        if self._is_qemu(dev):
            for item in out:
                item["state"] = "unwired"
            return out
        if self._host_only(dev):
            running = self.status(dev) == "running"
            linked = self._linked.get(dev["id"], {})
            for item in out:
                p = item["port"]
                shut = False
                if dev["type"] == "switch":
                    shut = bool(self._switch_cfg(dev).ports[p]["shutdown"])
                up = running and not shut and p in linked
                item["up"] = up
                item["state"] = "up" if up else "down"
            return out
        if self._ensure_client() is None:
            for item in out:
                item["up"] = True
            return out
        try:
            ctr = self.client.containers.get(self._name(dev["id"]))
            if ctr.status != "running":
                return out
            script = "; ".join(
                f"printf '%s ' {p}; cat /sys/class/net/{self._eth(dev, p)}/operstate 2>/dev/null || echo none"
                for p in range(count))
            res = ctr.exec_run(["sh", "-c", script], user="root")
            if getattr(res, "exit_code", 0) != 0:
                return out
            data = getattr(res, "output", b"")
            text = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
            for line in text.strip().splitlines():
                bits = line.split()
                if len(bits) != 2:
                    continue
                try:
                    p = int(bits[0])
                except ValueError:
                    continue
                if 0 <= p < count:
                    out[p]["state"] = bits[1]
                    out[p]["up"] = bits[1] in ("up", "unknown")
        except Exception:
            pass
        return out

    def statuses(self, topology):
        return {d["id"]: self.status(d) for d in topology["devices"]}

    # ---------- 设备卷 ----------
    def _volume(self, dev):
        return VOLUMES / dev["id"]

    def _svrp_ip(self, dev):
        """eNSP Pro 里 ENSP_HOST_IP_ADDRESS 是 1.1.x.y 的占位地址，不是真实容器 IP。"""
        n = int(dev["id"][:8], 16)
        return f"1.1.{n % 256}.{(n // 256) % 256}"

    def _ensure_volume(self, dev):
        vol = self._volume(dev)
        home, data = vol / "home", vol / "data"
        home.mkdir(parents=True, exist_ok=True)
        data.mkdir(parents=True, exist_ok=True)
        for d in (home, data):
            try:
                os.chmod(d, 0o777)
            except OSError:
                pass
        if dev["type"] == "router":
            self._seed_home(home)
        return vol

    def _seed_home(self, home):
        """init.sh 从 /home 取 vrpfile.ini 和 1.cfg，再 move 进 VRP 目录。

        只在首次创建容器时写；之后 /home/1.cfg 已被 init.sh 移走，
        重启不会再覆盖 VRP 里保存的配置。
        """
        files = {
            "vrpfile.ini": VRPFILE,
            "1.cfg": ROUTER_DEFAULT_CFG,
        }
        for name, text in files.items():
            p = home / name
            if not p.exists():
                p.write_text(text, encoding="utf-8")
                try:
                    os.chmod(p, 0o666)
                except OSError:
                    pass

    # ---------- 配置导入导出 ----------
    def read_config(self, dev):
        """读设备的启动配置。路由器在容器层，PC 在卷里，交换机是文本配置。"""
        if self._is_qemu(dev):
            return self._qemu.read_config(dev)
        if dev["type"] == "switch":
            return self._switch_cfg(dev).config_text(
                lambda i: if_name("switch", i))
        vol_cfg = self._volume(dev) / "home" / "1.cfg"
        if pcish(dev["type"]) or self.client is None:
            try:
                return vol_cfg.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""
        try:
            c = self.client.containers.get(self._name(dev["id"]))
            chunks = []
            stream, _ = c.get_archive(ROUTER_CFG)
            for chunk in stream:
                chunks.append(chunk)
            with tarfile.open(fileobj=io.BytesIO(b"".join(chunks)), mode="r") as tf:
                member = tf.next()
                if member is None or not member.isfile():
                    return ""
                data = tf.extractfile(member).read()
            return data.decode("utf-8", "replace")
        except Exception:
            try:
                return vol_cfg.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""

    def write_config(self, dev, text):
        """写回卷里的 1.cfg。路由器要重启，init.sh 会把它 move 进 VRP 目录。"""
        if self._is_qemu(dev):
            self._qemu.write_config(dev, text)
            return
        if dev["type"] == "switch":
            # 启动配置是整份替换：先回到出厂配置，再逐行执行
            cfg = SwitchConfig(dev["id"], CATALOG["switch"]["ports"],
                               SWITCH_DIR / f'{dev["id"]}.json')
            cfg.sysname = dev.get("name") or "HUAWEI"
            self._switch[dev["id"]] = cfg
            cli = self.switch_cli(dev)
            cli.run_script(text)
            cfg.save()
            if self._topo:
                self.rewire(self._topo)
            return
        vol = self._ensure_volume(dev)
        path = vol / "home" / "1.cfg"
        path.write_text(text, encoding="utf-8")
        try:
            os.chmod(path, 0o666)
        except OSError:
            pass

    # ---------- 启停 ----------
    def _set_progress(self, dev_id, pct, text=""):
        if pct >= 100:
            # 先亮一下 100%（图标这时还是"启动中"），1 秒后才消失变绿
            self._progress[dev_id] = {"pct": 100, "text": "已就绪",
                                      "ts": time.time()}
            dev_id = str(dev_id)

            def clear():
                cur = self._progress.get(dev_id)
                if cur and cur.get("pct") >= 100:
                    self._progress.pop(dev_id, None)
            threading.Timer(1.2, clear).start()
        else:
            self._progress[dev_id] = {"pct": int(pct), "text": text,
                                      "ts": time.time()}

    def progress(self):
        # 启动线程半路被打断（比如重启后端、批量启动中途异常）时进度会永远停在
        # 55/70，界面上的设备就一直黄着。超过 90 秒没再更新就当成过期清掉。
        now = time.time()
        for k, v in list(self._progress.items()):
            if (v.get("pct", 0) < 100
                    and now - float(v.get("ts") or now) > 90):
                self._progress.pop(k, None)
        return {k: {kk: vv for kk, vv in v.items() if kk != "ts"}
                for k, v in self._progress.items()}

    def trim_memory_cache(self, force=False, path=None):
        """回收 WSL 内干净的页缓存，把内存还给 Windows。

        只丢 clean page cache，不杀进程、不改设备状态；非 Linux/非 root
        时安全返回 False。默认节流，避免批量启动时反复 sync。
        """
        now = time.time()
        last = float(getattr(self, "_last_cache_trim", 0.0) or 0.0)
        if not force and now - last < CACHE_TRIM_MIN_INTERVAL:
            return False
        target = path or CACHE_TRIM_PATH
        try:
            if not os.path.exists(target):
                return False
            sync = getattr(os, "sync", None)
            if sync is not None:
                sync()
            with open(target, "w", encoding="ascii") as f:
                f.write("1\n")
            self._last_cache_trim = now
            return True
        except Exception as e:
            print(f"[memory] 回收页缓存失败: {e}")
            return False

    def _watch_ready(self, dev):
        """后台等设备真正就绪，进度走到 100%（同一台只留最后一个监听）。"""
        did = dev["id"]
        gens = getattr(self, "_watch_gen", None)
        if gens is None:
            gens = self._watch_gen = {}
        gen = gens.get(did, 0) + 1
        gens[did] = gen

        def run():
            end = time.time() + 300
            pct = 80
            self._set_progress(dev["id"], pct, "等待系统就绪")
            while time.time() < end:
                if gens.get(did) != gen:
                    return
                try:
                    if self.health(dev).get("ready"):
                        if did in self._pnp_pending:
                            self._pnp_pending.discard(did)
                            self._pnp_off(dev)
                        break
                except Exception:
                    pass
                # 等 VRP 启动时慢慢爬到 99，避免一直不动
                if gens.get(did) != gen:
                    return
                pct = min(99, pct + 1)
                self._set_progress(dev["id"], pct, "等待系统就绪")
                time.sleep(2)
            self._set_progress(dev["id"], 100)
            # AR/NE svrp 启动会留下大量可回收页缓存，就绪后立刻还给 Windows。
            self.trim_memory_cache()
        threading.Thread(target=run, daemon=True).start()

    def _watch_qemu_ready(self, dev):
        """后台等待真实镜像就绪；进程异常退出/超时写入可读错误。"""
        did = dev["id"]
        gens = getattr(self, "_watch_gen", None)
        if gens is None:
            gens = self._watch_gen = {}
        gen = gens.get(did, 0) + 1
        gens[did] = gen
        try:
            timeout = self._qemu.config(dev).get("startup_timeout_s", 360)
        except Exception:
            timeout = 360

        def run():
            end = time.time() + timeout
            pct = 25
            while time.time() < end:
                if gens.get(did) != gen:
                    return
                try:
                    h = self.health(dev)
                except Exception as e:
                    h = {"ready": False, "error": str(e),
                         "container": "exited", "qemu": True}
                if h.get("ready"):
                    self._set_progress(did, 100)
                    return
                err = h.get("error")
                if err and h.get("container") != "running":
                    self._set_progress(did, 100)
                    return
                if h.get("qemu") and h.get("container") != "running":
                    if not err:
                        self._qemu.mark_error(
                            dev, "真实镜像进程已退出，请查看日志：%s"
                            % self._qemu.qemu_stderr_path(dev))
                    self._set_progress(did, 100)
                    return
                pct = min(95, pct + 1)
                self._set_progress(did, pct, "等待系统就绪")
                time.sleep(2)
            if gens.get(did) == gen:
                msg = ("真实镜像启动超时（%ds）。日志：%s"
                       % (timeout, self._qemu.qemu_stderr_path(dev)))
                try:
                    self._qemu.stop(dev)
                except Exception:
                    pass
                self._qemu.mark_error(dev, msg)
                self._set_progress(did, 100)

        threading.Thread(target=run, daemon=True).start()

    def start(self, dev, topo=None, defer_release=False):
        if self._is_qemu(dev):
            self._set_progress(dev["id"], 10, "启动真实镜像")
            try:
                self._qemu.start(dev)
            except Exception as e:
                self._set_progress(dev["id"], 100)
                raise RuntimeError(str(e)) from e
            self._set_progress(dev["id"], 25, "等待系统就绪")
            if not defer_release:
                self._watch_qemu_ready(dev)
            return
        try:
            self._start_inner(dev, topo, defer_release)
        finally:
            if (not self._host_only(dev) and dev["type"] == "router"
                    and not defer_release):
                self._watch_ready(dev)
            elif not defer_release:
                self._set_progress(dev["id"], 100)

    def _start_inner(self, dev, topo=None, defer_release=False):
        if self._host_only(dev):
            self._power[dev["id"]] = "running"
            self._save_power()
            self._state[dev["id"]] = "running"
            if self.wiring and topo is not None:
                self.rewire(topo)
            return
        """起设备。topo 给了就在放行 VRP 前先把连线插好。

        VRP 的线卡只在启动时枚举一次端口，枚举时 veth 必须已经 up，
        否则端口永久 Physical down（PSP 不会重新读）。所以：
          1. 建容器 + 建全部端口 veth（down）
          2. 按拓扑把连线 up（对端没起来就留给后面 rewire）
          3. 才放行 init.sh 让 VRP 启动
        defer_release=True 时不做第 3 步，由调用方统一 release()（多设备批量启动）。
        """
        if self._ensure_client() is None:
            self._state[dev["id"]] = "running"
            return
        if dev["type"] == "router" and not self.wiring:
            raise RuntimeError(
                "路由器需要 Linux 后端：请在有 docker / ip / nsenter 的 Linux 上以 root 运行"
            )
        self._set_progress(dev["id"], 5, "创建容器")
        name = self._name(dev["id"])
        try:
            ctr = self.client.containers.get(name)
        except Exception:
            ctr = None
        if ctr is not None:
            # 停止过的容器保留着 VRP 配置，直接再启动，不要重建
            try:
                if ctr.status == "running":
                    # 上次可能在建 eth0 前失败，容器还挂在等待标志上
                    if dev["type"] == "router":
                        ctr.reload()
                        pid = int(ctr.attrs.get("State", {}).get("Pid") or 0)
                        booted = pid and self._if_exists(pid, "eth0")
                        if pid and not booted:
                            self._boot_router(ctr, dev)
                            booted = True
                        if self.wiring:
                            self.ensure_ports(dev)
                        if booted and not self._vrp_started(ctr):
                            # 端口建好后才能放行 init.sh，否则 VRP 初始化时看不到网口
                            self._patch_keepalive(ctr)
                            if topo is not None:
                                self._prewire(dev, topo)
                            if not defer_release:
                                self._release_router(dev)
                    elif self.wiring:
                        self.ensure_ports(dev)
                    return
                if dev["type"] == "router":
                    self._ready_flag(dev).unlink(missing_ok=True)
                ctr.start()
                if dev["type"] == "router":
                    self._boot_router(ctr, dev)
                else:
                    self._wait_pc_socket(ctr)
                if self.wiring:
                    self.ensure_ports(dev)
                self._set_progress(dev["id"], 55, "准备端口")
                if dev["type"] == "router":
                    self._patch_keepalive(ctr)
                    if topo is not None:
                        self._prewire(dev, topo)
                    if not defer_release:
                        self._set_progress(dev["id"], 70, "启动系统")
                        self._release_router(dev)
                return
            except Exception:
                try:
                    ctr.remove(force=True)
                except Exception:
                    pass

        vol = self._ensure_volume(dev)
        if dev["type"] == "router":
            self._ready_flag(dev).unlink(missing_ok=True)
        cfg = CATALOG[dev["type"]]

        if dev["type"] == "router":
            env = {
                "DOCKER0_IP": "N/A",
                "REBOOT_ON_EXCEPTION": "0",
                "SLOT_ID": "1",
                "SVRP_OUTER_PUBLISH": "1",
                "ENSP_HOST_IP_ADDRESS": self._svrp_ip(dev),
                "SHARED_HOME_PATH": "/home/",
                "SAVECFG_PATH": "/opt/svrp/router1/1-17/vrpv8/home/",
                "SAVELOG_PATH": "/opt/svrp/router1/1-17/vrpv8/logfile/",
                "HOT_STATS_HOME_PATH": "/opt/vrpv8/data/",
                "HOT_STATS_CFG_PATH": "/opt/vrpv8/conf/",
                "HOT_STATS_LOG_PATH": "/opt/svrp/router1/1-17/vrpv8/logfile/",
            }
            volumes = {
                str(vol / "home"): {"bind": "/home", "mode": "rw"},
                str(vol / "data"): {"bind": "/opt/vrpv8/data", "mode": "rw"},
            }
        else:
            env = {
                "DOCKER0_IP": "N/A",
                "REBOOT_ON_EXCEPTION": "0",
                "SLOT_ID": "1",
                "PC_OUTER_PUBLISH": "1",
                "DEVICE_TYPE": "sta" if dev["type"] == "sta" else "pc",
                "DEVICE_ID": dev["id"],
            }
            volumes = {
                str(vol / "home"): {"bind": "/opt/vrpv8/home", "mode": "rw"},
                str(vol / "data"): {"bind": "/opt/vrpv8/data", "mode": "rw"},
            }

        run_kwargs = dict(
            name=name,
            detach=True,
            privileged=True,
            tty=True,
            hostname=name,
            shm_size="1g",
            mem_limit=cfg.get("mem_limit", "8g"),
            pids_limit=4096,
            environment=env,
            volumes=volumes,
            network_mode="none",
        )
        # VRP 内部的 monitor 进程常驻吃满一个核；想省 CPU 可以设
        # ENS_CLONE_CPU_LIMIT=0.5（单位核）给每台路由器限个顶
        cpu_limit = os.getenv("ENS_CLONE_CPU_LIMIT", "").strip()
        if cpu_limit:
            try:
                run_kwargs["nano_cpus"] = int(float(cpu_limit) * 1e9)
            except ValueError:
                pass
        if dev["type"] == "router":
            run_kwargs["entrypoint"] = HOLD_ENTRYPOINT
        self._set_progress(dev["id"], 25, "启动容器")
        ctr = self.client.containers.run(self._image(dev), **run_kwargs)

        if dev["type"] == "router":
            self._boot_router(ctr, dev)
        else:
            # PC 的 pc_init.sh 会先删掉默认 eth0，等它删完再建 veth，避免被一起删掉
            self._wait_pc_socket(ctr)
        if self.wiring:
            self.ensure_ports(dev)
        # 新建容器时同样要等端口建好再放行 VRP
        if dev["type"] == "router":
            self._patch_keepalive(ctr)
            if topo is not None:
                self._prewire(dev, topo)
            if not defer_release:
                self._release_router(dev)

    def release(self, dev):
        """放行被 defer_release 挂住的 VRP。"""
        if self._is_qemu(dev):
            self._watch_qemu_ready(dev)
            return
        if self._ensure_client() is None or dev["type"] != "router":
            return
        try:
            ctr = self.client.containers.get(self._name(dev["id"]))
        except Exception:
            return
        if ctr.status != "running" or self._vrp_started(ctr):
            return
        self._release_router(dev)

    def _prewire(self, dev, topo):
        """把本设备所有已连、且对端在跑口的线先接通。

        VRP 枚举端口前必须已经有载波，否则端口永久 down；对端没起来时
        只把本端 eth up（veth 载波由对端决定，实际还是 down，等 rewire 补）。
        """
        if not self.wiring:
            return
        by_id = {d["id"]: d for d in topo.get("devices", [])}
        for link in topo.get("links", []):
            if link["a"] == dev["id"]:
                peer, port, peer_port = by_id.get(link["b"]), link["a_port"], link["b_port"]
            elif link["b"] == dev["id"]:
                peer, port, peer_port = by_id.get(link["a"]), link["b_port"], link["a_port"]
            else:
                continue
            if peer is None:
                continue
            try:
                if self.status(peer) == "running":
                    self._link_relay_up(link.get("id", ""), [(dev, port), (peer, peer_port)])
                else:
                    pid = self._pid(dev)
                    self._run(["nsenter", "-t", str(pid), "-n", "ip", "link", "set",
                               self._eth(dev, port), "up"])
            except Exception as e:
                print(f"[prewire] {dev['name']} 端口 {port} 预接失败: {e}")

    # ---------- 路由器 eth0 ----------
    def _ready_flag(self, dev):
        return self._volume(dev) / "home" / ".ensp_ready"

    def _boot_router(self, ctr, dev):
        """建好 eth0，但不放行 /init.sh：先等端口也建好再启动 VRP。"""
        try:
            self._prepare_mgmt_eth(ctr, dev)
        except Exception:
            # 不要放行，否则 init.sh 会在没有 eth0 的情况下启动 VRP 并失败。
            # 把容器停掉，下次启动重新走一遍引导，卷里的配置不受影响。
            try:
                ctr.stop(timeout=5)
            except Exception:
                pass
            raise

    def _patch_keepalive(self, ctr):
        """关掉线卡端口的 PSP 保活要求（见 KEEPALIVE_CFGS）。"""
        for path in KEEPALIVE_CFGS:
            try:
                ctr.exec_run(
                    ["sh", "-c",
                     f"test -f {path} && sed -i 's/isKeepalive=\"yes\"/isKeepalive=\"no\"/g' {path}"],
                    user="root",
                )
            except Exception as e:
                print(f"[keepalive] 补丁失败 {path}: {e}")

    @staticmethod
    def router_style(dev):
        """AR / NE 的界面命名（只影响显示，镜像 CLI 仍是 GE3/0/x）。"""
        icon = (dev.get("icon") or "").lower()
        model = (dev.get("model") or "").upper()
        if icon == "ar" or model.startswith("AR"):
            return "ar"
        if icon == "ne" or model.startswith("NE"):
            return "ne"
        # 没图标的老设备按镜像默认的 NE 处理
        return "ne"

    def _release_router(self, dev):
        """端口都建好后，放行 init.sh 让 VRP 启动。

        VRP 的 PSP 在启动时枚举网口并打开抓包句柄，之后不再感知接口重建，
        所以必须在它启动前把 eth1..ethN 全部准备好。
        """
        flag = self._ready_flag(dev)
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text("", encoding="utf-8")
        self._pnp_pending.add(dev["id"])

    def _pnp_off(self, dev):
        """VRP 起来后再关 PnP。

        1.cfg 里的 undo pnp enable 会在启动时被 PnP 初始化盖掉，
        表现为每次进系统/接口视图都打印 PNP State!!! 并带 * 提示符。
        只能等控制台就绪后补一次，命令本身不进配置，重启后由这里再关。
        """
        cmd = ("printf 'system-view\\nundo pnp enable\\ncommit\\nreturn\\nquit\\n' | "
               "timeout 4 script -qec '/opt/svrp/bin/time_client_tcp 1' /dev/null")
        try:
            ctr = self.client.containers.get(self._name(dev["id"]))
            if ctr.status != "running":
                return False
            ctr.exec_run(["sh", "-c", cmd], user="ftpvrpv8",
                         environment={"TERM": "xterm"})
            return True
        except Exception as e:
            print(f"[pnp] {dev['name']} 关闭 PnP 失败: {e}")
            return False

    def _vrp_started(self, ctr):
        try:
            code, _ = ctr.exec_run(
                ["sh", "-c", "pidof time_client_start start_svrp.sh >/dev/null"], user="root"
            )
            return code == 0
        except Exception:
            return False

    def _wait_pid(self, ctr, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            ctr.reload()
            pid = int(ctr.attrs.get("State", {}).get("Pid") or 0)
            if pid:
                return pid
            time.sleep(0.1)
        raise RuntimeError("容器没有启动")

    def _prepare_mgmt_eth(self, ctr, dev):
        pid = self._wait_pid(ctr)
        if self._if_exists(pid, "eth0"):
            subprocess.run(
                ["nsenter", "-t", str(pid), "-n", "ip", "addr", "add", f"{MGMT_IP}/24", "dev", "eth0"],
                capture_output=True,
            )
            self._run(["nsenter", "-t", str(pid), "-n", "ip", "link", "set", "eth0", "up"])
            return
        host_if = "em" + dev["id"][:8]
        peer = host_if + "p"
        subprocess.run(["ip", "link", "del", host_if], capture_output=True)
        self._run(["ip", "link", "add", host_if, "type", "veth", "peer", "name", peer])
        self._run(["ip", "link", "set", peer, "netns", str(pid)])
        self._run(["nsenter", "-t", str(pid), "-n", "ip", "link", "set", peer, "name", "eth0"])
        self._run(["nsenter", "-t", str(pid), "-n", "ip", "addr", "add", f"{MGMT_IP}/24", "dev", "eth0"])
        self._run(["nsenter", "-t", str(pid), "-n", "ip", "link", "set", "eth0", "up"])
        self._run(["ip", "link", "set", host_if, "up"])

    def stop(self, dev):
        if self._is_qemu(dev):
            self._set_progress(dev["id"], 30, "停止真实镜像")
            try:
                self._qemu.stop(dev)
            finally:
                self._state[dev["id"]] = "stopped"
                self._set_progress(dev["id"], 100)
            return
        if self._host_only(dev):
            self._power[dev["id"]] = "stopped"
            self._save_power()
            self._state[dev["id"]] = "stopped"
            return
        if self._ensure_client() is None:
            self._state[dev["id"]] = "stopped"
            return
        self._set_progress(dev["id"], 30, "停止容器")
        try:
            self.client.containers.get(self._name(dev["id"])).stop(timeout=10)
        except Exception:
            pass
        self.trim_memory_cache()
        self._set_progress(dev["id"], 100)

    def stop_all(self, topo):
        """停止拓扑内全部设备：容器并行 stop（每个最多等 10 秒），避免多设备串行等待。"""
        devices = list((topo or {}).get("devices", []))
        for d in devices:
            if self._host_only(d):
                self.stop(d)
        qemu_devs = [d for d in devices if self._is_qemu(d)]
        if qemu_devs:
            with ThreadPoolExecutor(max_workers=min(8, len(qemu_devs))) as ex:
                list(ex.map(self.stop, qemu_devs))
        if self._ensure_client() is None:
            for d in devices:
                if not self._host_only(d) and not self._is_qemu(d):
                    self._state[d["id"]] = "stopped"
            return
        pairs = []
        for d in devices:
            if self._host_only(d) or self._is_qemu(d):
                continue
            try:
                pairs.append((d, self.client.containers.get(self._name(d["id"]))))
            except Exception:
                self._state[d["id"]] = "stopped"
        def _stop_one(pair):
            d, ctr = pair
            self._set_progress(d["id"], 30, "停止容器")
            try:
                ctr.stop(timeout=10)
            except Exception:
                pass
            self._set_progress(d["id"], 100)
        if pairs:
            with ThreadPoolExecutor(max_workers=min(8, len(pairs))) as ex:
                list(ex.map(_stop_one, pairs))
        for d, _ in pairs:
            self._state[d["id"]] = "stopped"
        if pairs:
            self.trim_memory_cache()

    def remove(self, dev):
        if self._is_qemu(dev):
            self._set_progress(dev["id"], 10, "停止设备")
            self._qemu.remove(dev)
            self._state.pop(dev["id"], None)
            self._set_progress(dev["id"], 100)
            return
        self._set_progress(dev["id"], 10, "停止设备")
        if self.client is not None:
            try:
                self.client.containers.get(self._name(dev["id"])).remove(force=True)
            except Exception:
                pass
        self._set_progress(dev["id"], 60, "删除配置")
        self._state.pop(dev["id"], None)
        shutil.rmtree(self._volume(dev), ignore_errors=True)
        if dev["type"] == "switch":
            self._switch.pop(dev["id"], None)
            try:
                (SWITCH_DIR / f'{dev["id"]}.json').unlink(missing_ok=True)
            except OSError:
                pass
        self._set_progress(dev["id"], 100)

    def reset(self, dev):
        """删容器和卷，下次 start 就是出厂配置。"""
        self.remove(dev)

    def write_pc_config(self, dev, cfg, keys=None):
        """把 PC 的配置写进卷里的 1.cfg，保留文件里其他服务的配置。

        keys 为空时按老格式写 ipv4 五项；否则原样写 keys 里的键值
        （DNS/DHCP/FTP/HTTP/组播/IPv6 都是镜像自带的键名）。
        """
        vol = self._ensure_volume(dev)
        path = vol / "home" / "1.cfg"
        if keys:
            updates = {str(k): ("" if v is None else str(v))
                       for k, v in keys.items()}
        else:
            updates = {
                "ipv4.config.ip": cfg.get("ip", ""),
                "ipv4.config.ipmask": cfg.get("mask", ""),
                "ipv4.config.gateway": cfg.get("gateway", ""),
                "ipv4.config.dns1": cfg.get("dns1", ""),
                "ipv4.config.dns2": cfg.get("dns2", ""),
            }
        lines = []
        if path.exists():
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                lines = []
        seen, out = set(), []
        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key = stripped.split("=", 1)[0].strip()
                if key in updates:
                    out.append(f"{key} = {updates[key]}")
                    seen.add(key)
                    continue
            out.append(line)
        for key, value in updates.items():
            if key not in seen:
                out.append(f"{key} = {value}")
        path.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
        try:
            os.chmod(path, 0o666)
        except OSError:
            pass

    def pc_settings(self, dev):
        """整套 PC 设置（存在设备里）+ 容器 MAC。"""
        cfg = dict(dev.get("pc_cfg") or {})
        mac = ""
        if self.client is not None and not self._host_only(dev):
            try:
                c = self.client.containers.get(self._name(dev["id"]))
                net = (c.attrs.get("NetworkSettings") or {}).get("Networks") or {}
                for info in net.values():
                    if info.get("MacAddress"):
                        mac = info["MacAddress"]
                        break
                if not mac:
                    code, out = c.exec_run(
                        ["sh", "-c", "cat /sys/class/net/eth0/address"])
                    if code == 0:
                        mac = (out.decode("utf-8", "replace").strip())
            except Exception:
                mac = ""
        if not mac:
            mac = dev.get("mac") or ""
        return {"keys": cfg, "mac": mac}

    def save_pc_settings(self, dev, keys):
        """保存整套设置并下发（设备在跑才真正 apply）。"""
        dev["pc_cfg"] = {str(k): str(v) for k, v in (keys or {}).items()}
        self.write_pc_config(dev, {}, keys=dev["pc_cfg"])
        applied = False
        if self.status(dev) == "running":
            applied = self.apply_pc_settings(dev)
        return applied

    def apply_pc_settings(self, dev):
        """PC 的 IP 配置存在 /opt/vrpv8/home/1.cfg，启动后由 apply_settings.py 应用。"""
        if self._ensure_client() is None or not pcish(dev["type"]):
            return False
        try:
            c = self.client.containers.get(self._name(dev["id"]))
            c.reload()
            if c.status != "running":
                return False
            pid = int(c.attrs.get("State", {}).get("Pid") or 0)
            if not pid or not self._if_exists(pid, "eth0"):
                print(f"[pc] {dev['name']} 还没有 eth0，先连线再应用配置")
                return False
            code, _ = c.exec_run(
                ["sh", "-c", "test -f /opt/vrpv8/home/1.cfg"], user="root"
            )
            if code != 0:
                return False
            code, out = c.exec_run(
                ["/opt/ensp-pc/python/apply_settings.py", "/opt/vrpv8/home/1.cfg", "pc"],
                user="root",
            )
            if code != 0:
                text = out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out)
                print(f"[pc] {dev['name']} 应用配置失败: {text.strip()}")
                return False
            return True
        except Exception as e:
            print(f"[pc] {dev['name']} 应用配置失败: {e}")
            return False

    # ---------- 连线 ----------
    def _pid(self, dev):
        c = self.client.containers.get(self._name(dev["id"]))
        if c.status != "running":
            raise RuntimeError(f"{dev['name']} 未运行")
        return int(c.attrs["State"]["Pid"])

    def _eth(self, dev, port):
        return "eth" + str(port + CATALOG[dev["type"]].get("port_base", 0))

    def _run(self, cmd):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            detail = (r.stderr or r.stdout).strip()
            raise RuntimeError(f"{' '.join(cmd)} 失败：{detail}")
        return r

    def _if_exists(self, pid, name):
        return subprocess.run(
            ["nsenter", "-t", str(pid), "-n", "ip", "link", "show", name],
            capture_output=True,
        ).returncode == 0

    def _del_if(self, pid, name):
        subprocess.run(
            ["nsenter", "-t", str(pid), "-n", "ip", "link", "del", name],
            capture_output=True,
        )

    @staticmethod
    def _port_mac(dev, port):
        """给端口生成固定的本地管理 MAC：容器重建后 MAC 不变，对端 ARP 不会失效。"""
        h = hashlib.md5(f"{dev['id']}|{port}|mac".encode()).digest()
        return "02:%02x:%02x:%02x:%02x:%02x" % (h[0], h[1], h[2], h[3], h[4])

    def _set_mac(self, pid, eth, mac):
        try:
            self._run(["nsenter", "-t", str(pid), "-n", "ip", "link", "set",
                       eth, "address", mac])
        except Exception:
            pass

    def _port_tag(self, dev, port):
        """每个端口一个固定的 stub veth，和连线无关，设备启动时就建好。"""
        return "es" + hashlib.md5(f"{dev['id']}|{port}".encode()).hexdigest()[:12]

    def _stub_if(self, dev, port):
        """端口在宿主机 netns 里的那一端。"""
        return self._port_tag(dev, port) + "h"

    def ensure_ports(self, dev, ports=None):
        """把设备所有端口预建成 veth 对，残留宿主机侧一端，容器内改名 ethN 并 down。

        这样 VRP 启动时就能枚举到全部 GE3/0/0..9；连线时只需把两端 up，
        运行中改线也只改 link status，不新建接口。
        """
        if self._ensure_client() is None or not self.wiring or self._host_only(dev):
            return
        pid = self._pid(dev)
        count = CATALOG[dev["type"]]["ports"] if ports is None else ports
        for port in range(count):
            eth = self._eth(dev, port)
            if self._if_exists(pid, eth):
                # 不要给已存在的端口改 MAC：运行中改 MAC 会让对端 ARP 缓存失效，
                # 表现为「端口 up 但 ping 不通」。新端口在下面创建时才设。
                continue
            self._del_if(pid, eth)
            tag = self._port_tag(dev, port)
            host, inside = tag + "h", tag + "c"
            subprocess.run(["ip", "link", "del", host], capture_output=True)
            subprocess.run(["ip", "link", "del", inside], capture_output=True)
            try:
                for cmd in (
                    ["ip", "link", "add", host, "type", "veth", "peer", "name", inside],
                    ["ip", "link", "set", inside, "netns", str(pid)],
                    ["nsenter", "-t", str(pid), "-n", "ip", "link", "set", inside, "name", eth],
                    # veth 两端都 up 才通；宿主机 stub 端常 up，连线只切容器内一端
                    ["ip", "link", "set", host, "up"],
                    ["nsenter", "-t", str(pid), "-n", "ip", "link", "set", eth, "down"],
                ):
                    self._run(cmd)
                self._set_mac(pid, eth, self._port_mac(dev, port))
            except Exception as e:
                print(f"[ports] {dev['name']} {eth} 创建失败: {e}")

    def _ensure_wan(self):
        """云接外网的上联口：宿主机 veth(192.168.137.1/24) + 网段侧 stub。

        设备把网关指到 192.168.137.1，宿主机做 NAT（nftables masquerade）出去。
        只建一次，所有云网段共用同一个上联。
        """
        host, stub = "ensp-wan0", "ensp-wan0s"
        if not self._if_exists_host(host):
            subprocess.run(["ip", "link", "add", host, "type", "veth",
                            "peer", "name", stub], capture_output=True)
        subprocess.run(["ip", "addr", "flush", "dev", host], capture_output=True)
        subprocess.run(["ip", "addr", "add", "192.168.137.1/24", "dev", host],
                       capture_output=True)
        subprocess.run(["ip", "link", "set", host, "up"], capture_output=True)
        subprocess.run(["ip", "link", "set", stub, "up"], capture_output=True)
        subprocess.run(["sysctl", "-w", "net.ipv4.ip_forward=1"],
                       capture_output=True)
        # WSL 内核不支持 iptables 的 MASQUERADE，改用 nftables
        subprocess.run(["nft", "add", "table", "ip", "nat"], capture_output=True)
        subprocess.run(["nft", "add", "chain", "ip", "nat", "postrouting",
                        "{ type nat hook postrouting priority 100 ; }"],
                       capture_output=True)
        check = subprocess.run(["nft", "list", "chain", "ip", "nat", "postrouting"],
                               capture_output=True, text=True)
        if "192.168.137.0/24" not in (check.stdout or ""):
            subprocess.run(["nft", "add", "rule", "ip", "nat", "postrouting",
                            "ip", "saddr", "192.168.137.0/24", "masquerade"],
                           capture_output=True)
        return stub

    def _link_relay_up(self, link_id, pairs):
        """一条连线 = 一个用户态二层转发对。

        接口在开机时就建好且永不重建，VRP 的 PSP 抓包句柄一直有效；
        连线/断线只启停宿主机上的转发线程，等效于插拔网线。
        """
        old = self._relays.pop(link_id, None)
        if old is not None:
            old.stop()
        stubs = []
        for dev, port in pairs:
            self.ensure_ports(dev)
            stub = self._stub_if(dev, port)
            self._run(["ip", "link", "set", stub, "up"])
            # 容器内这一端也要 up，否则收不到对端保活帧
            pid = self._pid(dev)
            eth = self._eth(dev, port)
            self._run(["nsenter", "-t", str(pid), "-n", "ip", "link", "set", eth, "up"])
            stubs.append(stub)
        relay = _LinkRelay(stubs, link_id)
        relay.start()
        self._relays[link_id] = relay
        return link_id

    def _if_exists_host(self, name):
        return subprocess.run(
            ["ip", "link", "show", name], capture_output=True
        ).returncode == 0

    def _link_relay_down(self, link_id, pairs):
        relay = self._relays.pop(link_id, None)
        if relay is not None:
            relay.stop()
        for dev, port in pairs:
            try:
                pid = self._pid(dev)
                eth = self._eth(dev, port)
                subprocess.run(
                    ["nsenter", "-t", str(pid), "-n", "ip", "link", "set", eth, "down"],
                    capture_output=True,
                )
            except Exception:
                pass

    def connect(self, a, a_port, b, b_port, link_id=""):
        """把两端端口接到用户态转发对，链路在宿主机上直通。"""
        if self._is_qemu(a) or self._is_qemu(b):
            return
        if self._ensure_client() is None or not self.wiring:
            return
        if not link_id:
            link_id = hashlib.md5(f"{a['id']}|{a_port}|{b['id']}|{b_port}".encode()).hexdigest()[:12]
        self._link_relay_up(link_id, [(a, a_port), (b, b_port)])

    def disconnect(self, a, a_port, b, b_port, link_id=""):
        if self._is_qemu(a) or self._is_qemu(b):
            return
        if self._ensure_client() is None or not self.wiring:
            return
        if not link_id:
            link_id = hashlib.md5(f"{a['id']}|{a_port}|{b['id']}|{b_port}".encode()).hexdigest()[:12]
        self._link_relay_down(link_id, [(a, a_port), (b, b_port)])

    def _wireless(self, devices, running, stubs_by_dev):
        """STA 就近关联 AP：把 STA 的端口挂进 AP 所在网段的转发器。"""
        self._wifi = {}
        aps = [d for d in devices.values() if d.get("type") == "ap"]
        for sta in devices.values():
            if sta.get("type") != "sta" or sta["id"] not in running:
                continue
            if not sta.get("wifi"):
                continue
            best, best_d = None, 1e9
            for ap in aps:
                if ap["id"] != sta.get("wifi"):
                    continue
                dist = ((ap.get("x", 0) - sta.get("x", 0)) ** 2
                        + (ap.get("y", 0) - sta.get("y", 0)) ** 2) ** 0.5
                if dist > AP_COVER_RADIUS:      # 关联半径（和 AP 光圈半径一致）
                    continue
                key = next((k for k, ids in self._seg_devs.items()
                            if ap["id"] in ids), None)
                if not key:
                    continue
                if dist < best_d:
                    best, best_d = (ap, key), dist
            if not best:
                continue
            ap, key = best
            relay = self._relays.get(key)
            if relay is None:
                continue
            try:
                relay.attach(self._up_port(sta, 0))
                self._wifi[sta["id"]] = ap["id"]
            except Exception as e:
                print(f"[wifi] {sta['name']} 关联 {ap['name']} 失败: {e}")

    def wifi(self):
        if self._rewiring and self._wifi_snapshot is not None:
            return dict(self._wifi_snapshot)
        return dict(self._wifi)

    def wifi_ssid(self):
        if self._rewiring and self._ssid_snapshot is not None:
            return dict(self._ssid_snapshot)
        return dict(self._wifi_ssid)

    def _up_port(self, dev, port):
        """把设备某个端口的宿主机 stub 和容器内 eth 都 up，返回 stub 名。"""
        self.ensure_ports(dev)
        stub = self._stub_if(dev, port)
        self._run(["ip", "link", "set", stub, "up"])
        pid = self._pid(dev)
        self._run(["nsenter", "-t", str(pid), "-n", "ip", "link", "set",
                   self._eth(dev, port), "up"])
        return stub

    def _pair_relay(self, link_id, pairs):
        stubs = [self._up_port(dev, port) for dev, port in pairs]
        relay = _LinkRelay(stubs, link_id)
        relay.start()
        self._relays[link_id] = relay

    def _segment_stp(self, devices, comp, clinks, running):
        """算这个交换网段的生成树，返回 (显示用信息, {端口key: 阻塞的VLAN})。"""
        switches = {}
        for did in comp:
            dev = devices.get(did)
            if not dev or dev["type"] != "switch" or did not in running:
                continue
            cfg = self._switch_cfg(dev)
            if cfg.stp_root == "primary":
                prio = 0
            elif cfg.stp_root == "secondary":
                prio = 4096
            else:
                prio = cfg.stp_priority
            switches[did] = {"priority": prio,
                             "mac": cfg.stp_mac(dev.get("name")),
                             "enabled": cfg.stp_enabled}
        def admin_up(did, port):
            pc = self._switch_cfg(devices[did]).ports.get(port) or {}
            return not pc.get("shutdown")

        edges = []
        for l in clinks:
            if l["a"] in switches and l["b"] in switches:
                if not (admin_up(l["a"], l["a_port"])
                        and admin_up(l["b"], l["b_port"])):
                    continue
                edges.append(((l["a"], l["a_port"]), (l["b"], l["b_port"])))

        def cost(dev, port):
            cfg = self._switch_cfg(devices[dev])
            pc = cfg.ports.get(port) or {}
            return int(pc.get("stp_cost") or 0) or DEFAULT_PATH_COST

        def edged(dev, port):
            cfg = self._switch_cfg(devices[dev])
            pc = cfg.ports.get(port) or {}
            return bool(pc.get("stp_edged"))

        info = compute_stp(switches, edges, cost, edged)
        blocked = {}
        for did, rows in info.items():
            cfg = self._switch_cfg(devices[did])
            for port, row in rows["ports"].items():
                if row["state"] != "discarding":
                    continue
                allowed = cfg.allowed(port)
                if allowed:
                    blocked[f"{did}:{port}"] = set(allowed)
        if blocked:
            names = []
            for did, rows in info.items():
                for port, row in rows["ports"].items():
                    if row["state"] == "discarding":
                        names.append(f'{devices[did]["name"]} {if_name("switch", port)}')
            print(f"[stp] 阻塞: {', '.join(names)}")
        return info, blocked

    def svc_peer(self, ip):
        """按 IP 找软件设备（交换机/AC），给 stelnet、ftp 用。"""
        ip = str(ip or "").strip()
        topo = self._topo or {}
        for dev in topo.get("devices", []):
            kind = dev.get("type")
            if kind not in ("switch", "ac"):
                continue
            try:
                cfg = (self._switch_cfg(dev) if kind == "switch"
                       else self._wlan_cfg(dev))
            except Exception:
                continue
            ips = []
            for v in (cfg.vlanifs or {}).values():
                if v.get("ip"):
                    ips.append(v["ip"])
            lb = getattr(cfg, "loopback", None) or {}
            if lb.get("ip"):
                ips.append(lb["ip"])
            mgmt = getattr(cfg, "mgmt", None) or {}
            if mgmt.get("ip"):
                ips.append(mgmt["ip"])
            if ip in ips:
                make = ((lambda d=dev: self.switch_cli(d)) if kind == "switch"
                        else (lambda d=dev: self.ac_cli(d)))
                return {"name": dev.get("name", ""), "cfg": cfg,
                        "make_cli": make}
        return None

    def _switch_cfg(self, dev):
        cfg = self._switch.get(dev["id"])
        if cfg is None:
            cfg = SwitchConfig.load(
                dev["id"], CATALOG["switch"]["ports"],
                SWITCH_DIR / f'{dev["id"]}.json')
            if not cfg.sysname and not cfg.path.exists():
                cfg.sysname = dev.get("name") or "HUAWEI"
                cfg.save()
            self._switch[dev["id"]] = cfg
        return cfg

    def switch_cli(self, dev):
        """给桌面控制台用的、带回调的软件交换机命令行。"""
        cfg = self._switch_cfg(dev)
        relay = self._relay_by_dev.get(dev["id"])

        def link_state(i):
            p = relay.ports.get(f'{dev["id"]}:{i}') if relay else None
            return bool(p and p["up"] and p["vlans"])

        def mac_table(vlan=None):
            if relay is None:
                return []
            rows = []
            for r in relay.mac_table(vlan):
                if r["dev"] == dev["id"] and r["port"] is not None:
                    rows.append({"mac": r["mac"], "vlan": r["vlan"],
                                 "port": int(r["port"])})
            return rows

        def changed():
            self._sync_sysname(dev, cfg.sysname)
            if self._topo:
                try:
                    self.rewire(self._topo)
                except Exception as e:
                    print(f"[switch] {dev['name']} 重新接线失败: {e}")

        def stp_info():
            relay = self._relay_by_dev.get(dev["id"])
            info = (getattr(relay, "stp", {}) or {}).get(dev["id"])
            return info

        def ping_cb(ip, count=5):
            relay = self._relay_by_dev.get(dev["id"])
            port = cfg.l3_port_for(ip)
            gw = None
            if port is None:
                hit = cfg.route_for(ip)
                if hit:
                    port, gw = hit
            if port is None and relay is not None:
                # 没有三层口就用 Vlanif 做源（普通三层交换机的 ping）
                lines = relay.vif_ping(dev["id"], ip, count)
                if lines is not None:
                    return lines
            if port is None:
                return [f"Error: 没有到 {ip} 的路由"
                        "（先 undo portswitch 配 IP，或 ip route-static 0.0.0.0 0.0.0.0 网关）。"]
            if relay is None:
                return [f"Error: {dev['name']} 不在任何链路里。"]
            lines = relay.l3_ping(dev["id"], port, ip, count, gw_ip=gw)
            if lines is None:
                return [f"Error: 三层接口没有接到链路上。"]
            return lines

        cli = SwitchCLI(cfg, lambda i: if_name("switch", i), changed,
                        link_state, mac_table,
                        history=self._cli_history.setdefault(dev["id"], []),
                        ping_cb=ping_cb, stp_info=stp_info)
        cli.peer = self.svc_peer
        cli.attach_tree(model_for(dev))
        return cli

    def _sync_sysname(self, dev, name):
        """CLI 里改 sysname，界面上的设备名跟着变（重名就不动）。"""
        name = (name or "").strip()[:24]
        if not name or name == dev.get("name"):
            return
        topo = self._topo
        if topo is None:
            topo = store.load()
            self._topo = topo
        if any(d["id"] != dev["id"] and d.get("name") == name
               for d in topo.get("devices", [])):
            return
        hit = False
        for d in topo.get("devices", []):
            if d["id"] == dev["id"]:
                d["name"] = name
                hit = True
        try:
            store.save(topo)
        except Exception as e:
            print(f"[sysname] 保存设备名失败: {e}", flush=True)
        dev["name"] = name

    def _wlan_cfg(self, ac):
        cfg = self._wlan.get(ac["id"])
        if cfg is None:
            cfg = WlanConfig.load(WLAN_DIR / f'{ac["id"]}.json')
            if not cfg.sysname:
                cfg.sysname = ac.get("name") or "AC"
            self._wlan[ac["id"]] = cfg
        return cfg

    def ac_cli(self, dev):
        cfg = self._wlan_cfg(dev)
        topo = self._topo or {}
        names = {d["id"]: d.get("name", "") for d in topo.get("devices", [])}

        def ap_rows():
            out = []
            for apid, st in (self._aps or {}).items():
                apid_key = str(st.get("ap_id") or apid)
                ap_cfg = cfg.aps.get(apid_key) or {}
                out.append({
                    "ap_id": st.get("ap_id") or "",
                    "mac": st.get("mac", ""),
                    "name": names.get(apid, st.get("name", "")),
                    "group": st.get("group", ""),
                    "ip": st.get("ip") or self._ap_ips.get(apid, ""),
                    "type": ap_cfg.get("type") or "AP",
                    "state": "nor" if st.get("state") in ("up", "fat")
                    else "fault",
                    "fail_reason": (st.get("reason") or ""),
                    "fail_time": st.get("fail_time") or "",
                    "ssid": st.get("ssid") or "",
                    "vlan": st.get("vlan") or "",
                    "bssid": st.get("mac") or "",
                    "sta": sum(1 for s, a in self._wifi.items() if a == apid),
                    "uptime": "10S" if st.get("state") == "up" else "-",
                })
            out.sort(key=lambda r: str(r.get("ap_id")))
            return out

        def sta_rows():
            rows = []
            for sid, h in (self._roam_rows() or {}).items():
                rows.append({
                    "id": sid, "name": names.get(sid, ""),
                    "mac": h.get("mac", ""), "ip": h.get("ip", ""),
                    "ap_name": h.get("ap_name", ""),
                    "ssid": h.get("ssid", ""),
                    "vlan": h.get("home_vlan") or 0,
                    "roam": h.get("events") or [],
                })
            return rows

        def changed():
            self._sync_sysname(dev, cfg.sysname)
            if self._topo:
                try:
                    self.rewire(self._topo)
                except Exception as e:
                    print(f"[ac] {dev['name']} 重新计算上线失败: {e}")

        def ac_ping(ip, count=5):
            relay = self._relay_by_dev.get(dev["id"])
            if relay is None:
                return [f"Error: {dev['name']} 不在任何链路里。"]
            lines = relay.vif_ping(dev["id"], ip, count)
            if lines is None:
                return [f"Error: 没有到 {ip} 的路由（先配 Vlanif 或静态路由）。"]
            return lines

        cli = AcCLI(cfg, dev.get("name", "AC"), ap_rows, sta_rows, changed,
                    history=self._cli_history.setdefault(dev["id"], []),
                    ping_cb=ac_ping)
        cli.peer = self.svc_peer
        cli.attach_tree(model_for(dev))
        return cli

    def soft_cli(self, dev):
        """AP / USG：没有镜像，命令行整条走 VRP 命令树。"""
        dtype = dev.get("type")
        model = model_for(dev)
        ports = [if_name(dtype, i) for i in range(CATALOG[dtype]["ports"])]
        return SoftCLI(dev, model,
                       on_change=lambda name, d=dev: self._sync_sysname(d, name),
                       history=self._cli_history.setdefault(dev["id"], []),
                       running=self.status(dev) == "running",
                       ports=ports)

    def save_wlan(self, ac, data):
        cfg = self._wlan_cfg(ac)
        if "ssid" in data and str(data["ssid"]).strip():
            cfg.ssid = str(data["ssid"]).strip()[:32]
        if data.get("security") in ("open", "wpa2"):
            cfg.security = data["security"]
        if "password" in data:
            cfg.password = str(data["password"])[:63]
        try:
            cfg.vlan = max(0, min(4094, int(data.get("vlan") or 0)))
        except (TypeError, ValueError):
            cfg.vlan = 0
        if data.get("auth") in ("no-auth", "mac"):
            cfg.auth = data["auth"]
        if "enabled" in data:
            cfg.enabled = bool(data["enabled"])
        cfg.save()
        return cfg

    def wlan_state(self, topology=None):
        if self._rewiring and self._wlan_snapshot is not None:
            return copy.deepcopy(self._wlan_snapshot)
        topo = topology or self._topo or {"devices": []}
        names = {d["id"]: d["name"] for d in topo.get("devices", [])}
        aps = []
        for ap_id, st in self._aps.items():
            item = dict(st)
            item["id"] = ap_id
            item["name"] = names.get(ap_id, st.get("name", ap_id))
            item["ac_name"] = names.get(st.get("ac"), "")
            item["ip"] = st.get("ip") or (self._ap_ips or {}).get(ap_id, "")
            item["sta"] = sum(1 for s, a in self._wifi.items() if a == ap_id)
            aps.append(item)
        acs = []
        for d in topo.get("devices", []):
            if d.get("type") != "ac":
                continue
            cfg = self._wlan_cfg(d)
            acs.append({"id": d["id"], "name": d["name"],
                        "ssid": cfg.ssid, "security": cfg.security,
                        "vlan": cfg.vlan, "auth": cfg.auth,
                        "enabled": cfg.enabled,
                        "running": self.status(d) == "running"})
        data = {"aps": aps, "acs": acs,
                "ssid": acs[0]["ssid"] if acs else DEFAULT_SSID}
        if not self._rewiring:
            self._wlan_snapshot = copy.deepcopy(data)
        return data

    def ap_state(self, ap_id):
        return dict(self._aps.get(ap_id, {}))

    # ---------- DHCP 地址分配 ----------
    # 无线是模拟的，AP 没有真网卡，STA 的地址也是按 AC/交换机的 DHCP 配置
    # 直接算出来再下发到容器里（不跑 real DHCP 报文，省内存）。
    def _lease_table(self):
        if not hasattr(self, "_leases") or self._leases is None:
            try:
                self._leases = json.loads(LEASE_FILE.read_text(encoding="utf-8"))
            except Exception:
                self._leases = {}
        return self._leases

    def _dhcp_service(self, vlan, devices, running):
        """这个 VLAN 里谁发地址：返回 (server_id, pool, gw, net) 或 None。"""
        import ipaddress
        for did, dev in devices.items():
            if did not in running or dev["type"] != "switch":
                continue
            v = self._switch_cfg(dev).vlanifs.get(vlan) or {}
            if not v.get("dhcp") or not v.get("ip") or v.get("shutdown"):
                continue
            try:
                net = ipaddress.IPv4Network(
                    f'{v["ip"]}/{v.get("mask") or 24}', strict=False)
            except ValueError:
                continue
            if v["dhcp"] == "interface":
                gw = (v.get("gw_list") or [None])[0] or v["ip"]
                return did, {"network": str(net.network_address),
                             "mask": net.prefixlen, "gateway": gw,
                             "server": v["ip"]}, gw, net
            if v["dhcp"] == "relay" and v.get("relay"):
                for aid, ac in devices.items():
                    if ac["type"] != "ac" or aid not in running:
                        continue
                    acfg = self._wlan_cfg(ac)
                    if not acfg.dhcp:
                        continue
                    if v["relay"] not in [
                            x.get("ip") for x in acfg.vlanifs.values()]:
                        continue
                    for pool in acfg.pools.values():
                        try:
                            pn = ipaddress.IPv4Network(
                                f'{pool["network"]}/{pool.get("mask") or 24}',
                                strict=False)
                        except ValueError:
                            continue
                        if pn == net:
                            gw = pool.get("gateway") or v["ip"]
                            return did, pool, gw, net
        # AC 自己在这个 VLAN 开 global
        for aid, ac in devices.items():
            if aid not in running or ac["type"] != "ac":
                continue
            acfg = self._wlan_cfg(ac)
            v = acfg.vlanifs.get(vlan) or {}
            if not acfg.dhcp or v.get("dhcp") != "global" or not v.get("ip"):
                continue
            try:
                net = ipaddress.IPv4Network(
                    f'{v["ip"]}/{v.get("mask") or 24}', strict=False)
            except ValueError:
                continue
            for pool in acfg.pools.values():
                try:
                    pn = ipaddress.IPv4Network(
                        f'{pool["network"]}/{pool.get("mask") or 24}',
                        strict=False)
                except ValueError:
                    continue
                if pn == net:
                    gw = pool.get("gateway") or v["ip"]
                    return aid, pool, gw, net
        return None

    def _lease(self, key, vlan, svc):
        """按设备（MAC）拿地址：同一个设备同一 VLAN 不会跳。"""
        import ipaddress
        if not svc:
            return None
        _, pool, gw, net = svc
        tbl = self._lease_table()
        cur = tbl.get(key)
        if cur and cur.get("vlan") == vlan:
            try:
                if ipaddress.IPv4Address(cur["ip"]) in net:
                    return cur
            except ValueError:
                pass
        used = {ipaddress.IPv4Address(v["ip"]) for k, v in tbl.items()
                if k != key and v.get("vlan") == vlan}
        used.add(ipaddress.IPv4Address(gw))
        srv = pool.get("server")
        if srv:
            used.add(ipaddress.IPv4Address(srv))
        used.add(net.network_address)
        used.add(net.broadcast_address)
        skip = ipaddress.IPv4Address(pool.get("gateway") or gw)
        used.add(skip)
        for host in net.hosts():
            if host in used:
                continue
            rec = {"ip": str(host), "mask": str(net.netmask),
                   "gw": gw, "vlan": vlan}
            tbl[key] = rec
            self._leases_dirty = True
            # 记到发地址那台设备的池子里，display ip pool 才看得到已用
            srv_dev = svc[0] if svc else None
            dev = None
            if srv_dev:
                try:
                    from . import store as _store
                    topo = self._topo or _store.load()
                    dev = next((d for d in topo.get("devices", [])
                                if d["id"] == srv_dev), None)
                except Exception:
                    dev = None
            if dev and dev.get("type") == "switch":
                cfg = self._switch_cfg(dev)
                cfg.dhcp_leases.setdefault(str(vlan), {})[key] = {
                    "ip": rec["ip"], "mac": key}
                cfg.save()
            return rec
        return None

    def _lease_flush(self):
        if not getattr(self, "_leases_dirty", False):
            return
        try:
            LEASE_FILE.write_text(json.dumps(self._leases, ensure_ascii=False,
                                             indent=1), encoding="utf-8")
            self._leases_dirty = False
        except OSError:
            pass

    def _ap_reachable(self, ac, ac_ip, vlan, devices, running):
        """AP 到 AC 的三层可达：AP 所在 VLAN 有网关，而且有交换机直连 AC 的网段。

        旁挂三层组网就是这样：AP 在 VLAN10、AC 在 VLAN100，靠汇聚交换机
        的 Vlanif 互相路由，不需要 AP 和 AC 在同一个二层 VLAN。
        """
        import ipaddress
        if not ac_ip:
            return False
        try:
            acaddr = ipaddress.IPv4Address(ac_ip)
        except ValueError:
            return False
        has_gw = False          # AP 有默认网关
        has_ac = False          # 有设备直连 AC 所在网段
        for did, dev in devices.items():
            if did not in running or dev["type"] != "switch":
                continue
            cfg = self._switch_cfg(dev)
            for vid, v in cfg.vlanifs.items():
                if not v.get("ip"):
                    continue
                try:
                    net = ipaddress.IPv4Network(
                        f'{v["ip"]}/{v.get("mask") or 24}', strict=False)
                except ValueError:
                    continue
                if vid == vlan:
                    has_gw = True
                if acaddr in net:
                    has_ac = True
        return has_gw and has_ac

    def _roam_rows(self):
        """STA 的归属 VLAN / 漫游轨迹：落盘，重启后地址和归属 VLAN 不丢。"""
        if not hasattr(self, "_roam") or self._roam is None:
            try:
                self._roam = json.loads(ROAM_FILE.read_text(encoding="utf-8"))
            except Exception:
                self._roam = {}
        return self._roam

    def _roam_flush(self):
        try:
            ROAM_FILE.write_text(json.dumps(self._roam, ensure_ascii=False,
                                            indent=1), encoding="utf-8")
        except OSError:
            pass

    def _apply_sta_net(self, sta, lease):
        """把 DHCP 拿到的地址下发到 STA 容器（不变就不重复下）。"""
        sid = sta["id"]
        key = (lease["ip"], lease["mask"], lease["gw"])
        if getattr(self, "_sta_applied", None) is None:
            self._sta_applied = {}
        if self._sta_applied.get(sid) == key:
            return
        cfg = {"ip": lease["ip"], "mask": lease["mask"],
               "gateway": lease["gw"], "dns1": "", "dns2": ""}
        sta["pc"] = cfg
        self._sta_applied[sid] = key
        try:
            self.write_pc_config(sta, cfg)
            if self.status(sta) == "running":
                self.apply_pc_settings(sta)
        except Exception as e:
            print(f"[sta] {sta['name']} 下发地址失败: {e}")

    def rewire(self, topology):
        """重建转发，中途不把半成品状态暴露给界面（见 _wifi_snapshot）。"""
        self._rewiring = True
        try:
            self._rewire(topology)
        finally:
            self._wifi_snapshot = dict(self._wifi)
            self._ssid_snapshot = dict(self._wifi_ssid)
            self._rewiring = False

    def _rewire(self, topology):
        """按拓扑重建全部转发。

        普通链路是两端一对一；交换机 / 云 / AP 组成的网段用一个
        VlanRelay：每个 VLAN 一张并查集，端口按 access/trunk 配置决定
        能进哪个 VLAN，等价于交换机内部的二层转发。停机的设备端口 VLAN
        集合为空，等于拔掉了它所有的线。
        """
        self._topo = topology
        self._seg_devs = {}
        self._relay_by_dev = {}
        self._wifi = {}
        self._wifi_ssid = {}
        self._aps = {}
        self._linked = {}
        for key in list(self._relays):
            relay = self._relays.pop(key)
            try:
                relay.stop()
            except Exception:
                pass

        devices = {d["id"]: d for d in topology.get("devices", [])}
        links = topology.get("links", [])
        qemu_ids = {did for did, d in devices.items() if self._is_qemu(d)}
        if qemu_ids:
            links = [l for l in links
                     if l["a"] not in qemu_ids and l["b"] not in qemu_ids]
        if not links:
            return
        running = {did for did, d in devices.items() if self.status(d) == "running"}
        bridges = {did for did, d in devices.items()
                   if d.get("type") in ("switch", "cloud", "ap", "ac")}
        self._has_ac = any(d.get("type") == "ac" for d in devices.values())
        self._ap_ips = {}
        self._sta_ips = {}
        for d in devices.values():
            if d.get("type") == "ap":
                self._aps[d["id"]] = {
                    "name": d.get("name", ""),
                    "state": "off", "reason": "AP 未启动", "ssid": "",
                    "mac": ap_mac(d["id"]),
                }
        for l in links:
            self._linked.setdefault(l["a"], {})[l["a_port"]] = l["b"]
            self._linked.setdefault(l["b"], {})[l["b_port"]] = l["a"]

        parent = {did: did for did in devices}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for l in links:
            if l["a"] in bridges or l["b"] in bridges:
                union(l["a"], l["b"])

        comps = {}
        for did in devices:
            if did in bridges:
                comps.setdefault(find(did), set()).add(did)
        for l in links:
            if l["a"] in bridges or l["b"] in bridges:
                root = find(l["a"])
                comps.setdefault(root, set()).update((l["a"], l["b"]))

        # 1) 不含桥设备的直连链路：一对一转发
        for l in links:
            a, b = devices.get(l["a"]), devices.get(l["b"])
            if not a or not b or l["a"] in bridges or l["b"] in bridges:
                continue
            if l["a"] not in running or l["b"] not in running:
                continue
            try:
                self._pair_relay(l["id"], [(a, l["a_port"]), (b, l["b_port"])])
            except Exception as e:
                print(f"[rewire] {a['name']}-{b['name']} 失败: {e}")

        # 2) 每个交换网段
        for root, comp in comps.items():
            clinks = [l for l in links
                      if l["a"] in comp and l["b"] in comp]
            if not clinks:
                continue
            plist = {}
            for l in clinks:
                for did, port in ((l["a"], l["a_port"]), (l["b"], l["b_port"])):
                    dev = devices.get(did)
                    if not dev:
                        continue
                    key = f"{did}:{port}"
                    if key in plist:
                        continue
                    typ = dev["type"]
                    p = {"dev": did, "port": port, "vlans": None,
                         "pvid": 1, "tagged": False, "tagged_vlans": set(),
                         "l3": None}
                    if typ == "switch":
                        cfg = self._switch_cfg(dev)
                        pc = cfg.ports.get(port)
                        if did in running and pc and cfg.is_l3(port):
                            # undo portswitch：端口变成路由口，作为主机挂在链路上
                            p["l3"] = {"ip": pc["ip"], "mask": pc["mask"],
                                       "mac": cfg.hwaddr, "arp": cfg.arp}
                        elif did in running and pc:
                            p["vlans"] = set(cfg.allowed(port))
                            p["pvid"] = int(pc["pvid"])
                            p["tagged"] = cfg.tagged(port)
                            p["tagged_vlans"] = cfg.tagged_vlans(port)
                        else:
                            p["vlans"] = set()
                    elif typ == "ac":
                        # AC 自己也有端口 VLAN 配置（trunk 放通业务/管理 VLAN）
                        cfg = self._wlan_cfg(dev)
                        if did in running:
                            p["vlans"] = set(cfg.port_vlans(port))
                            p["pvid"] = int(cfg.port(port)["pvid"])
                        else:
                            p["vlans"] = set()
                    elif typ in ("cloud", "ap"):
                        p["vlans"] = None if did in running else set()
                    else:
                        p["vlans"] = None if did in running else set()
                    plist[key] = p

            # 非桥设备没有自己的 VLAN 配置，继承对端交换机端口
            for _ in range(6):
                changed = False
                for l in clinks:
                    ka, kb = f'{l["a"]}:{l["a_port"]}', f'{l["b"]}:{l["b_port"]}'
                    pa, pb = plist.get(ka), plist.get(kb)
                    if not pa or not pb:
                        continue
                    if pa["vlans"] is not None and pb["vlans"] is None:
                        pb["vlans"] = set(pa["vlans"])
                        pb["pvid"] = pa["pvid"]
                        if pb["l3"]:
                            pb["tagged"], pb["tagged_vlans"] = False, set()
                        else:
                            # 对端是 trunk：主机侧也要按 802.1q 收标签帧
                            # （路由器 dot1q 子接口就是靠这个）
                            pb["tagged"] = pa["tagged"]
                            pb["tagged_vlans"] = set(pa["tagged_vlans"])
                        changed = True
                    elif pb["vlans"] is not None and pa["vlans"] is None:
                        pa["vlans"] = set(pb["vlans"])
                        pa["pvid"] = pb["pvid"]
                        if pa["l3"]:
                            pa["tagged"], pa["tagged_vlans"] = False, set()
                        else:
                            pa["tagged"] = pb["tagged"]
                            pa["tagged_vlans"] = set(pb["tagged_vlans"])
                        changed = True
                if not changed:
                    break
            for p in plist.values():
                if p["vlans"] is None:
                    p["vlans"] = {1}

            # STP：同网段里所有交换机一起算生成树，阻塞端口不转发
            stp, stp_block = self._segment_stp(devices, comp, clinks,
                                               running)

            relay = VlanRelay(f"seg-{root[:6]}")
            relay.stp = stp
            # 交换机的 Vlanif 用 dhcp-alloc：先从服务器的池子里拿地址
            for did in comp:
                dev = devices.get(did)
                if (not dev or dev["type"] != "switch" or did not in running):
                    continue
                cfg = self._switch_cfg(dev)
                for vid, v in cfg.vlanifs.items():
                    if not v.get("client"):
                        continue
                    svc = self._dhcp_service(int(vid), devices, running)
                    if not svc:
                        continue
                    mac = ":".join(cfg.hwaddr.split(":"))
                    lease = self._lease(mac, int(vid), svc)
                    if not lease:
                        continue
                    v["ip"] = lease["ip"]
                    v["mask"] = lease["mask"]
                    cfg.dhcp_leases[str(vid)] = {"ip": lease["ip"],
                                                 "mac": mac}
                    cfg.save()

            # 交换机 / AC 上有 IP 的 Vlanif（网关）：交给转发器做三层
            for did in comp:
                dev = devices.get(did)
                if not dev or did not in running:
                    continue
                if dev["type"] == "switch":
                    cfg = self._switch_cfg(dev)
                    vmap = cfg.vif_map()
                    hw = cfg.hwaddr
                elif dev["type"] == "ac":
                    # AC 的 Vlanif：capwap source / DHCP 服务都要靠它
                    acfg = self._wlan_cfg(dev)
                    vmap = {vid: (v.get("ip"), v.get("mask"))
                            for vid, v in acfg.vlanifs.items()
                            if v.get("ip") and not v.get("shutdown")}
                    hw = _wlan_hwaddr(did)
                else:
                    continue
                if not vmap:
                    continue
                parts = hw.split(":")
                vifs = {}
                for vid, (vip, vmask) in vmap.items():
                    last = (int(parts[-1], 16) ^ vid) & 0xff
                    mac = ":".join(parts[:-1] + [f"{last:02x}"])
                    vifs[vid] = {"ip": vip, "mask": vmask, "mac": mac,
                                 "arp": {}}
                relay.vifs[did] = vifs
                locals_ = {v["ip"] for v in vifs.values() if v.get("ip")}
                if dev["type"] == "switch":
                    lb = self._switch_cfg(dev).loopback or {}
                    if lb.get("ip"):
                        locals_.add(lb["ip"])
                    relay.routes[did] = list(self._switch_cfg(dev).routes)
                else:
                    lb = acfg.loopback or {}
                    if lb.get("ip"):
                        locals_.add(lb["ip"])
                    relay.routes[did] = list(acfg.routes)
                relay.locals[did] = locals_

            # ---- AP 上线判定（只看配置：capwap、认证、VAP）----
            all_ac = [d for d in devices.values() if d["type"] == "ac"]
            acs_in = [did for did in comp
                      if devices[did]["type"] == "ac" and did in running]
            for apid in [did for did in comp
                         if devices[did]["type"] == "ap"]:
                ap = devices[apid]
                apkey = next((k for k in plist
                              if k.startswith(apid + ":")), None)
                st = dict(self._aps.get(apid) or {})
                st.update(name=ap.get("name", ""), mac=ap_mac(apid))
                self._aps[apid] = st
                if apid not in running:
                    st.update(state="off", reason="AP 未启动", ssid="", ip="")
                    continue
                if not apkey or not plist[apkey]["vlans"]:
                    st.update(state="no-link", reason="AP 没有有线连接",
                              ssid="", ip="")
                    continue
                mvlan = int(plist[apkey]["pvid"])
                st["mgmt_vlan"] = mvlan
                if not self._has_ac:
                    st.update(state="fat", reason="没有 AC，胖 AP 模式",
                              ssid=DEFAULT_SSID, vlan=mvlan)
                    continue
                if not acs_in:
                    st.update(state="ac-down",
                              reason="AC 未启动" if not [
                                  d for d in all_ac if d["id"] in running]
                              else "AC 不在这个网段", ssid="", ip="")
                    continue
                hit = None
                for acid in acs_in:
                    cfg = self._wlan_cfg(devices[acid])
                    if not cfg.enabled or not cfg.capwap_ip():
                        continue
                    if not self._ap_reachable(devices[acid], cfg.capwap_ip(),
                                              mvlan, devices, running):
                        continue
                    hit = (acid, cfg)
                    break
                if not hit:
                    st.update(state="unreachable",
                              reason="AP 到 AC 三层不通（capwap source）",
                              ssid="", ip="")
                    continue
                acid, cfg = hit
                st["ac"] = acid
                st["ac_ip"] = cfg.capwap_ip()
                if cfg.ap_auth == "mac":
                    ent = cfg.ap_entry(st["mac"])
                    if not ent:
                        st.update(state="unauth",
                                  reason="The AP is not in the MAC whitelist",
                                  ssid="", ip="",
                                  fail_time=time.strftime(
                                      "%Y-%m-%d/%H:%M:%S"))
                        continue
                    group = ent.get("group") or "default"
                    st["ap_id"] = next((k for k, v in cfg.aps.items()
                                        if v is ent), "")
                else:
                    group = "default"
                st["group"] = group
                if not cfg.group_vap(group):
                    # AP 上线了，但 AP 组没绑 VAP：只能广播默认 SSID
                    st.update(state="up", ssid=DEFAULT_SSID, vlan=mvlan,
                              reason="AP 组没有绑定 VAP（只广播默认 SSID）",
                              security="open")
                    continue
                svlan = cfg.vap_business_vlan(group)
                sec, pw = cfg.vap_security(group)
                st.update(state="up", ssid=cfg.vap_ssid(group),
                          vlan=svlan or mvlan, security=sec, password=pw,
                          reason="")

            # ---- STA 归属 VLAN：漫游后地址和 VLAN 不变 ----
            roam = self._roam_rows()
            for gone in [k for k in roam if k not in devices]:
                roam.pop(gone, None)
            sta_plan = {}
            for sta in devices.values():
                sid = sta["id"]
                if sta.get("type") != "sta" or sid not in running:
                    continue
                apid = sta.get("wifi")
                if not apid or apid not in comp:
                    # 断开无线（或 AP 不在了）：归属 VLAN 清掉，下次重新按当前 AP 算
                    if roam.get(sid) and not apid:
                        roam[sid].pop("home_vlan", None)
                        roam[sid].pop("ap", None)
                    continue
                ast = self._aps.get(apid) or {}
                if ast.get("state") not in ("up", "fat"):
                    continue
                apkey = next((k for k in plist
                              if k.startswith(apid + ":")), None)
                if not apkey or not plist[apkey]["vlans"]:
                    continue
                ap = devices.get(apid)
                dist = ((ap.get("x", 0) - sta.get("x", 0)) ** 2
                        + (ap.get("y", 0) - sta.get("y", 0)) ** 2) ** 0.5
                if dist > AP_COVER_RADIUS:
                    continue
                svc_vlan = int(ast.get("vlan") or 0)
                hist = roam.get(sid) or {}
                home = hist.get("home_vlan") or svc_vlan \
                    or int(plist[apkey]["pvid"])
                # 漫游到别的业务 VLAN 时，流量要由 AC 引回原 VLAN：
                # 直接把 STA 的无线口挂到“归属 VLAN 的网关口”上模拟这条隧道
                gw_key = None
                if svc_vlan and home != svc_vlan:
                    for k2, pp in plist.items():
                        if pp.get("dev") == sid or not pp.get("vlans"):
                            continue
                        d2 = devices.get(pp.get("dev")) or {}
                        if d2.get("type") not in ("router", "switch"):
                            continue
                        if (home in (pp.get("tagged_vlans") or ())
                                or pp.get("pvid") == home):
                            gw_key = k2
                            break
                sta_plan[sid] = {"ap": apid, "apkey": apkey, "vlan": home,
                                 "name": ap.get("name", ""),
                                 "gw_key": gw_key}
                # 漫游到另一个 VLAN 的 AP 时，归属 VLAN 的流量靠 AC 引回来
                plist[apkey]["vlans"] = set(plist[apkey]["vlans"]) | {home}
                sta["_roam_vlan"] = home
            relay.switch_ids = {did for did in comp
                                if devices[did]["type"] == "switch"}
            stubs = 0
            for key, p in plist.items():
                dev = devices[p["dev"]]
                stub = None
                if dev["type"] not in ("switch", "cloud", "ap", "ac") and p["dev"] in running:
                    try:
                        stub = self._up_port(dev, p["port"])
                        stubs += 1
                    except Exception as e:
                        print(f"[rewire] {dev['name']} 端口 {p['port']} 接线失败: {e}")
                relay.add_port(key, dev=p["dev"], port=p["port"], stub=stub,
                               vlans=p["vlans"], pvid=p["pvid"],
                               tagged=p["tagged"],
                               tagged_vlans=p.get("tagged_vlans") or set(),
                               l3=p.get("l3"),
                               blocked=stp_block.get(key),
                               bridge=dev["type"] in ("switch", "cloud", "ap",
                                                       "ac"))
            for l in clinks:
                relay.add_link(f'{l["a"]}:{l["a_port"]}',
                               f'{l["b"]}:{l["b_port"]}')

            # 云的上联口：接进同一个 VLAN 组（NAT 出去）
            clouds = [did for did in comp
                      if devices[did]["type"] == "cloud" and did in running]
            if clouds:
                wan = set()
                for key, p in plist.items():
                    if p["dev"] in clouds:
                        wan |= p["vlans"]
                if wan:
                    try:
                        wan_stub = self._ensure_wan()
                        relay.add_port("wan", stub=wan_stub, vlans=wan, pvid=1)
                        stubs += 1
                        for key, p in plist.items():
                            if p["dev"] in clouds:
                                relay.add_link("wan", key)
                    except Exception as e:
                        print(f"[rewire] 云上联口失败: {e}")

            # ---- 把 STA 无线口接进它的归属 VLAN，再建组 ----
            for sid, plan in sta_plan.items():
                sta = devices.get(sid)
                if not sta:
                    continue
                try:
                    stub = self._up_port(sta, 0)
                except Exception as e:
                    print(f"[wifi] {sta['name']} 接线失败: {e}")
                    continue
                skey = f"{sid}:0"
                relay.add_port(skey, dev=sid, port=0, stub=stub,
                               vlans={plan["vlan"]}, pvid=plan["vlan"])
                relay.add_link(skey, plan["apkey"])
                if plan.get("gw_key"):
                    relay.add_link(skey, plan["gw_key"])
                self._wifi[sid] = plan["ap"]
                self._wifi_ssid[sid] = (self._aps.get(plan["ap"]) or {}).get(
                    "ssid") or DEFAULT_SSID
                stubs += 1
            relay.build()

            # ---- 地址分配：AP 从 AC 池，STA 从业务 VLAN 的 DHCP ----
            for apid in [did for did in comp
                         if devices[did]["type"] == "ap"]:
                st = self._aps.get(apid) or {}
                if st.get("state") not in ("up", "fat"):
                    continue
                mvlan = int(st.get("mgmt_vlan") or 0)
                svc = self._dhcp_service(mvlan, devices, running) if mvlan else None
                lease = self._lease(st.get("mac", apid), mvlan, svc) if svc else None
                if lease:
                    st.update(ip=lease["ip"], server="" if not svc else svc[0])
                    self._ap_ips[apid] = lease["ip"]
                else:
                    st.update(ip="", reason=st.get("reason") or "AP 拿不到 IP")
                self._aps[apid] = st

            for sid, plan in sta_plan.items():
                sta = devices.get(sid)
                st = self._aps.get(plan["ap"]) or {}
                svc = self._dhcp_service(plan["vlan"], devices, running)
                mac = ap_mac(sid)
                lease = self._lease(mac, plan["vlan"], svc) if svc else None
                hist = roam.setdefault(sid, {})
                hp = json.dumps(lease or {}, sort_keys=True)
                svlan = int(st.get("vlan") or 0)
                if hist.get("ap") and hist["ap"] != plan["ap"]:
                    hist.setdefault("events", []).append({
                        "type": "L3" if svlan and svlan != plan["vlan"] else "L2",
                        "bssid": st.get("mac", ""),
                        "ac_ip": st.get("ac_ip", ""),
                        "time": time.strftime("%Y/%m/%d %H:%M:%S"),
                        "ap": plan["name"],
                    })
                hist.update({"ap": plan["ap"], "ap_name": plan["name"],
                             "home_vlan": hist.get("home_vlan") or plan["vlan"],
                             "ssid": st.get("ssid") or DEFAULT_SSID,
                             "ip": (lease or {}).get("ip", ""),
                             "net": hp, "mac": mac,
                             "ac": st.get("ac", "")})
                if lease:
                    self._sta_ips[sid] = lease["ip"]
                    self._apply_sta_net(sta, lease)

            self._roam_flush()
            if not stubs and not relay.links:
                continue
            relay.start()
            self._relays["seg:" + root] = relay
            self._seg_devs["seg:" + root] = set(comp)
            for did in comp:
                self._relay_by_dev[did] = relay
        # 让每台交换机的地址池显示对得上全局租约表
        try:
            tbl = self._lease_table()
            for dev in devices.values():
                if dev.get("type") != "switch" or dev["id"] not in running:
                    continue
                cfg = self._switch_cfg(dev)
                for vid, v in cfg.vlanifs.items():
                    if not v.get("dhcp") or not v.get("ip"):
                        continue
                    import ipaddress as _ip
                    net = _ip.IPv4Network(
                        f'{v["ip"]}/{v.get("mask") or 24}', strict=False)
                    row = {}
                    for mac, rec in tbl.items():
                        try:
                            if rec.get("vlan") == vid and _ip.IPv4Address(
                                    rec["ip"]) in net:
                                row[mac] = {"ip": rec["ip"], "mac": mac}
                        except (ValueError, KeyError):
                            continue
                    if row != cfg.dhcp_leases.get(str(vid)):
                        cfg.dhcp_leases[str(vid)] = row
                        cfg.save()
        except Exception as e:
            print(f"[dhcp] 同步地址池显示失败: {e}")

        # OSPF：算完所有网段，把学到的路由装进各转发器
        try:
            ospf_routes = self._ospf_table(devices, running)
            for did, rows in ospf_routes.items():
                dev = devices.get(did) or {}
                try:
                    if dev.get("type") == "switch":
                        self._switch_cfg(dev).ospf_routes = rows
                    elif dev.get("type") == "ac":
                        self._wlan_cfg(dev).ospf_routes = rows
                except Exception:
                    pass
                relay = self._relay_by_dev.get(did)
                if not relay:
                    continue
                have = {(r["net"], r["mask"]) for r in relay.routes.get(did, [])}
                for r in rows:
                    if (r["net"], r["mask"]) not in have:
                        relay.routes.setdefault(did, []).append(r)
        except Exception as e:
            print(f"[ospf] 计算路由失败: {e}")
        self._lease_flush()

    # ---------- OSPF（软件设备的简化实现）----------
    # 真机上 OSPF 要跑 Hello/DBD/LSU 报文；软件交换机和软件 AC 之间没必要
    # 真发包，直接按配置算：谁能到谁、谁宣告了哪些网段，然后把路由装进
    # 转发器的路由表。R1 是真实 VRP，不参与这个域（用静态路由代替）。
    def _ospf_iface_addrs(self, dev):
        """设备上参与 OSPF 的接口地址：[(ip, mask)]。"""
        out = []
        if dev["type"] == "switch":
            cfg = self._switch_cfg(dev)
            for v in cfg.vlanifs.values():
                if v.get("ip") and not v.get("shutdown"):
                    out.append((v["ip"], v.get("mask") or "255.255.255.0"))
            for i in sorted(cfg.ports):
                p = cfg.ports[i]
                if not p.get("portswitch", True) and p.get("ip"):
                    out.append((p["ip"], p.get("mask") or "255.255.255.0"))
            lb = cfg.loopback or {}
            ospf = cfg.ospf or {}
        elif dev["type"] == "ac":
            cfg = self._wlan_cfg(dev)
            for v in cfg.vlanifs.values():
                if v.get("ip") and not v.get("shutdown"):
                    out.append((v["ip"], v.get("mask") or "255.255.255.0"))
            lb = cfg.loopback or {}
            ospf = cfg.ospf or {}
        else:
            return [], {}, {}, None
        if lb.get("ip"):
            out.append((lb["ip"], "255.255.255.255"))
        return out, ospf, (lb or {}), None

    def _ospf_table(self, devices, running):
        """返回 {dev_id: [routes]}：OSPF 学到的路由。"""
        import ipaddress
        info = {}
        for did, dev in devices.items():
            if did not in running or dev["type"] not in ("switch", "ac"):
                continue
            addrs, ospf, lb, _ = self._ospf_iface_addrs(dev)
            if not ospf or not (ospf.get("areas") or {}):
                continue
            adv = []
            for area, nets in (ospf.get("areas") or {}).items():
                for e in nets:
                    try:
                        wild = ipaddress.IPv4Address(e["wild"])
                        base = ipaddress.IPv4Address(e["net"])
                        plen = 32 - bin(int(wild)).count("1")
                        net = ipaddress.IPv4Network(
                            f"{base}/{plen}", strict=False)
                    except (ValueError, KeyError):
                        continue
                    for ip, mask in addrs:
                        try:
                            iface = ipaddress.IPv4Network(f"{ip}/{mask}",
                                                          strict=False)
                        except ValueError:
                            continue
                        if ipaddress.IPv4Address(ip) in net:
                            adv.append(iface)
            if adv:
                info[did] = {"addrs": addrs, "adv": adv, "area": area}
        routes = {did: [] for did in info}
        ids = list(info)
        for a in ids:
            for b in ids:
                if a == b:
                    continue
                # 找两台设备共同的直连网段，作为下一跳
                hop = None
                for ipa, ma in info[a]["addrs"]:
                    try:
                        neta = ipaddress.IPv4Network(f"{ipa}/{ma}",
                                                     strict=False)
                    except ValueError:
                        continue
                    for ipb, mb in info[b]["addrs"]:
                        if ipb == ipa:
                            continue
                        if ipaddress.IPv4Address(ipb) in neta:
                            hop = ipb
                            break
                    if hop:
                        break
                if not hop:
                    continue
                for net in info[b]["adv"]:
                    routes[a].append({"net": str(net.network_address),
                                      "mask": str(net.netmask),
                                      "gw": hop})
        return routes

    # ---------- 抓包 ----------
    def start_capture(self, dev, port):
        """在端口的宿主机 stub veth 上抓包。"""
        if self._is_qemu(dev):
            raise RuntimeError("真实镜像设备的数据面抓包尚未接入（本轮仅支持启停/内存准入/资源统计）")
        if self._ensure_client() is None or not self.wiring:
            raise RuntimeError("抓包需要 Linux 宿主机上的 root / ip / nsenter")
        if not 0 <= port < CATALOG[dev["type"]]["ports"]:
            raise RuntimeError("端口超出范围")
        key = (dev["id"], port)
        if key in self._captures:
            return self._captures[key]["path"]
        extra = {}
        if self._host_only(dev):
            # 交换机/云/AP 没有容器/端口 veth：临时插一个 tap 到该网段的转发器
            key = next((k for k, ids in self._seg_devs.items()
                        if dev["id"] in ids), None)
            relay = self._relays.get(key) if key else None
            if relay is None:
                raise RuntimeError("这个设备还没接进网段，先连一条线再抓")
            tap, tap_s = f"cap{dev['id'][:6]}", f"cap{dev['id'][:6]}s"
            subprocess.run(["ip", "link", "del", tap], capture_output=True)
            subprocess.run(["ip", "link", "add", tap, "type", "veth",
                            "peer", "name", tap_s], capture_output=True)
            subprocess.run(["ip", "link", "set", tap, "up"], capture_output=True)
            subprocess.run(["ip", "link", "set", tap_s, "up"], capture_output=True)
            pkey = f"{dev['id']}:{port}"
            vlans = set((relay.ports.get(pkey) or {}).get("vlans") or {1})
            relay.attach(tap_s, dev=dev["id"], port=port, vlans=vlans,
                         mirror=True,
                         mirror_of=pkey if pkey in relay.ports else None)
            host = tap
            extra = {"tap": tap, "relay": key, "tap_s": tap_s}
        else:
            pid = self._pid(dev)
            eth = self._eth(dev, port)
            if not self._if_exists(pid, eth):
                self.ensure_ports(dev, port + 1)
            host = self._stub_if(dev, port)
        CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
        path = CAPTURE_DIR / f"{dev['id']}_{port}_{int(time.time())}.pcap"
        want_py = os.getenv("ENS_CLONE_CAPTURE") == "python"
        if not want_py and shutil.which("tcpdump"):
            proc = subprocess.Popen(
                ["tcpdump", "-i", host, "-s", "0", "-U", "-w", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            time.sleep(0.5)
            if proc.poll() is not None:
                err = ""
                if proc.stderr:
                    err = proc.stderr.read().decode("utf-8", "replace").strip()
                raise RuntimeError(f"tcpdump 启动失败：{err or '未知错误'}")
        else:
            proc = _PyCapture(host, path)
            proc.start()
        self._captures[key] = {"proc": proc, "path": path, **extra}
        return path

    def stop_capture(self, dev_id, port):
        entry = self._captures.pop((dev_id, port), None)
        if not entry:
            return None
        proc = entry["proc"]
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        if entry.get("tap"):
            relay = self._relays.get(entry.get("relay"))
            if relay is not None:
                relay.detach(entry.get("tap_s", ""))
            subprocess.run(["ip", "link", "del", entry["tap"]],
                           capture_output=True)
        return entry["path"]

    def device_log(self, dev):
        """设备日志：容器取 docker logs，软件设备留给桌面端导出控制台记录。"""
        if self._is_qemu(dev):
            return self._qemu.log_text(dev)
        if self._ensure_client() is None or self._host_only(dev):
            return ""
        try:
            c = self.client.containers.get(self._name(dev["id"]))
            out = c.logs(tail=1500, timestamps=False)
            if isinstance(out, bytes):
                out = out.decode("utf-8", "replace")
            return out
        except Exception as e:
            return f"(读取日志失败: {e})\n"

    def capture_device(self, dev, seconds=5):
        """设备级抓包：把这台设备所有已连线的端口抓一遍，合并成一个 pcap。"""
        topo = self._topo or store.load()
        ports = set()
        for l in topo.get("links", []):
            if l["a"] == dev["id"]:
                ports.add(l["a_port"])
            elif l["b"] == dev["id"]:
                ports.add(l["b_port"])
        if not ports:
            raise RuntimeError("这台设备还没有连线，没有报文可抓")
        started = []
        for port in sorted(ports):
            try:
                started.append(self.start_capture(dev, port))
            except Exception as e:
                print(f"[capture] {dev['name']} 端口 {port} 启动失败: {e}")
        if not started:
            raise RuntimeError("所有端口的抓包都没起来")
        time.sleep(max(1, min(60, int(seconds or 5))))
        files = []
        for port in sorted(ports):
            p = self.stop_capture(dev["id"], port)
            if p and Path(p).is_file():
                files.append(Path(p))
        if not files:
            raise RuntimeError("没有抓到任何报文")
        out = CAPTURE_DIR / f"dev_{dev['id']}_{int(time.time())}.pcap"
        with out.open("wb") as w:
            head = None
            for f in files:
                data = f.read_bytes()
                if head is None:
                    head = data[:24]
                    w.write(data)
                elif len(data) > 24:
                    w.write(data[24:])
        return out

    def captures(self):
        out = []
        for (dev_id, port), entry in self._captures.items():
            out.append({
                "dev_id": dev_id,
                "port": port,
                "file": entry["path"].name,
                "running": entry["proc"].poll() is None,
            })
        return out

    def capture_file(self, name):
        if Path(name).name != name:
            return None
        path = CAPTURE_DIR / name
        return path if path.is_file() else None

    # ---------- 控制台 ----------
    def _port_listening(self, ctr, hex_port):
        try:
            code, _ = ctr.exec_run(
                ["sh", "-c",
                 f"awk '$2 ~ /:{hex_port}$/ {{f=1}} END {{exit !f}}' /proc/net/tcp /proc/net/tcp6"],
                user="root",
            )
            return code == 0
        except Exception:
            return False

    def _wait_port(self, ctr, hex_port, timeout=300):
        end = time.time() + timeout
        while time.time() < end:
            ctr.reload()
            if ctr.status != "running":
                return False
            if self._port_listening(ctr, hex_port):
                return True
            time.sleep(2)
        return False

    def _diag(self, ctr, lines=40):
        """VRP 的启动日志在 /home/startup.log，比 docker logs 有用。"""
        try:
            code, out = ctr.exec_run(
                ["sh", "-c", f"tail -n {lines} /home/startup.log 2>/dev/null"],
                user="root",
            )
            text = out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out)
            if text.strip():
                return text
        except Exception:
            pass
        try:
            return ctr.logs(tail=lines).decode("utf-8", "replace")
        except Exception:
            return ""

    def _wait_pc_socket(self, ctr, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            try:
                ctr.reload()
                if ctr.status != "running":
                    return False
                code, _ = ctr.exec_run(
                    ["sh", "-c", "test -S /opt/vrpv8/data/console/server.sock"],
                    user="root",
                )
                if code == 0:
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def _exec_socket(self, ctr, cmd, user=None, workdir=None, env=None):
        exec_id = self.client.api.exec_create(
            ctr.id,
            cmd,
            stdin=True,
            tty=True,
            stdout=True,
            stderr=True,
            user=user,
            workdir=workdir,
            environment=env,
        )["Id"]
        sock = self.client.api.exec_start(exec_id, tty=True, socket=True)
        # 返回三件套：exec id、裸 socket（读写用）、外层包装（收尾时要一起关，否则漏 fd）
        return exec_id, getattr(sock, "_sock", sock), sock

    async def _bridge(self, ws, exec_id, raw, wrapper=None, ctr=None, state=None):
        loop = asyncio.get_running_loop()
        stop = threading.Event()

        def reader():
            while not stop.is_set():
                try:
                    chunk = raw.recv(4096)
                except Exception:
                    break
                if not chunk:
                    break
                if state is not None and not state.get("seen"):
                    state["seen"] = True
                try:
                    asyncio.run_coroutine_threadsafe(
                        ws.send_text(json.dumps({"t": "o", "d": chunk.decode("utf-8", "replace")})),
                        loop,
                    )
                except Exception:
                    break
            try:
                asyncio.run_coroutine_threadsafe(ws.send_text(json.dumps({"t": "x"})), loop)
            except Exception:
                pass

        threading.Thread(target=reader, daemon=True).start()
        try:
            while True:
                msg = await ws.receive_text()
                try:
                    m = json.loads(msg)
                except Exception:
                    raw.sendall(msg.encode())
                    continue
                if m.get("t") == "i":
                    raw.sendall(m.get("d", "").encode())
                elif m.get("t") == "r":
                    try:
                        self.client.api.exec_resize(
                            exec_id, height=int(m.get("r", 24)), width=int(m.get("c", 80))
                        )
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            stop.set()
            # 收尾：关掉 socket，并把容器里这次 exec 的进程杀掉。
            # 不清的话 pc_console_client 会一直挂着，下次连控制台时
            # 终端被旧会话占住，敲命令只回显不执行（就是"回不了车"那种现象）。
            try:
                # 先查 pid 再关 socket：关掉之后 exec 已经结束，就查不到 Pid 了
                info = self.client.api.exec_inspect(exec_id)
                pid = (info or {}).get("Pid")
                if pid and ctr is not None:
                    ctr.exec_run(
                        ["sh", "-c",
                         f"pkill -9 -P {pid} 2>/dev/null; kill -9 {pid} 2>/dev/null"],
                        user="root")
            except Exception:
                pass
            try:
                wrapper.close()
            except Exception:
                pass
            for obj in (raw, wrapper):
                if obj is None:
                    continue
                try:
                    obj.close()
                except Exception:
                    pass

    async def _switch_console(self, ws, dev):
        if self.status(dev) != "running":
            await ws.send_text(json.dumps({
                "t": "o",
                "d": f"\r\n{dev['name']} 未启动。右键设备 →「启动这台」，再打开控制台。\r\n",
            }))
            return
        # 桌面端打开窗口后会先按窗口大小 resize 一次；原来的 30 行屏幕
        # 被裁到 20 行时会把刚打印的横幅裁掉（表现为控制台一片空白）。
        # 等它 resize 完再发横幅。
        await asyncio.sleep(0.55)
        cli = self.switch_cli(dev)
        head = (
            f"\r\nHuawei Versatile Routing Platform Software\r\n"
            f"ENSP-LSW Software, Version 1.0\r\n"
            f"Copyright (C) 2000-2020 HUAWEI TECH CO., LTD\r\n\r\n"
            f"Info: 当前是软件交换机，二层转发由宿主机完成，{dev['name']} 正常。\r\n"
        )
        await ws.send_text(json.dumps({"t": "o", "d": head + cli.prompt() + " "}))
        while True:
            msg = await ws.receive_text()
            try:
                obj = json.loads(msg)
                if not isinstance(obj, dict):
                    obj = {"d": msg}
            except Exception:
                obj = {"d": msg}
            if obj.get("t") == "role":
                try:
                    cli.set_auth(str(obj.get("role") or ""),
                                 obj.get("privilege"))
                    await ws.send_text(json.dumps({
                        "t": "o",
                        "d": ("[auth] role=%s privilege=%s\r\n"
                              % (cli.auth_role, cli.auth_privilege)),
                    }))
                except Exception as e:
                    await ws.send_text(json.dumps({
                        "t": "o", "d": "Error: %s\r\n" % e,
                    }))
                continue
            data = obj.get("d", "")
            if not data:
                continue
            out = await asyncio.to_thread(cli.feed, data)
            if out:
                await ws.send_text(json.dumps({"t": "o", "d": out}))

    async def _ac_console(self, ws, dev):
        if self.status(dev) != "running":
            await ws.send_text(json.dumps({
                "t": "o",
                "d": f"\r\n{dev['name']} 未启动。右键设备 →「启动这台」，再打开控制台。\r\n",
            }))
            return
        await asyncio.sleep(0.55)
        cli = self.ac_cli(dev)
        head = (
            f"\r\nHuawei Versatile Routing Platform Software\r\n"
            f"VRP (R) software, Version 5.170 (AC6508 V200R022C00SPC100)\r\n"
            f"Copyright (C) 2011-2022 HUAWEI TECH CO., LTD\r\n\r\n"
            f"Info: {dev['name']} 已启动，AP 上线状态用 display ap all 查看。\r\n"
        )
        await ws.send_text(json.dumps({"t": "o", "d": head + cli.prompt() + " "}))
        while True:
            msg = await ws.receive_text()
            try:
                obj = json.loads(msg)
                if not isinstance(obj, dict):
                    obj = {"d": msg}
            except Exception:
                obj = {"d": msg}
            if obj.get("t") == "role":
                try:
                    cli.set_auth(str(obj.get("role") or ""),
                                 obj.get("privilege"))
                    await ws.send_text(json.dumps({
                        "t": "o",
                        "d": ("[auth] role=%s privilege=%s\r\n"
                              % (cli.auth_role, cli.auth_privilege)),
                    }))
                except Exception as e:
                    await ws.send_text(json.dumps({
                        "t": "o", "d": "Error: %s\r\n" % e,
                    }))
                continue
            data = obj.get("d", "")
            if not data:
                continue
            out = await asyncio.to_thread(cli.feed, data)
            if out:
                await ws.send_text(json.dumps({"t": "o", "d": out}))

    async def _soft_console(self, ws, dev):
        """AP / USG：没有固件镜像，用 VRP 命令树当命令行。"""
        if self.status(dev) != "running":
            await ws.send_text(json.dumps({
                "t": "o",
                "d": f"\r\n{dev['name']} 未启动。右键设备 →「启动这台」，再打开控制台。\r\n",
            }))
            return
        await asyncio.sleep(0.55)
        cli = self.soft_cli(dev)
        title = ("AirEngine 9700" if dev["type"] == "ap"
                 else "VRP (R) software, Version 5.170 (USG6000F-E)")
        head = (
            f"\r\nHuawei Versatile Routing Platform Software\r\n"
            f"{title}\r\n"
            f"Copyright (C) 2000-2023 HUAWEI TECH CO., LTD\r\n\r\n"
            f"Info: {dev['name']} 没有固件镜像，命令行由 VRP 命令树提供（? 查看命令）。\r\n"
        )
        await ws.send_text(json.dumps({"t": "o", "d": head + cli.prompt() + " "}))
        while True:
            msg = await ws.receive_text()
            try:
                obj = json.loads(msg)
                if not isinstance(obj, dict):
                    obj = {"d": msg}
            except Exception:
                obj = {"d": msg}
            if obj.get("t") == "role":
                try:
                    cli.set_auth(str(obj.get("role") or ""),
                                 obj.get("privilege"))
                    await ws.send_text(json.dumps({
                        "t": "o",
                        "d": ("[auth] role=%s privilege=%s\r\n"
                              % (cli.auth_role, cli.auth_privilege)),
                    }))
                except Exception as e:
                    await ws.send_text(json.dumps({
                        "t": "o", "d": "Error: %s\r\n" % e,
                    }))
                continue
            data = obj.get("d", "")
            if not data:
                continue
            out = await asyncio.to_thread(cli.feed, data)
            if out:
                await ws.send_text(json.dumps({"t": "o", "d": out}))

    async def _qemu_console(self, ws, dev):
        if not self._qemu.alive(dev):
            await ws.send_text(json.dumps({
                "t": "o",
                "d": f"\r\n{dev['name']} 未启动。请先启动真实镜像设备。\r\n",
            }))
            return
        try:
            cfg = self._qemu.config(dev)
        except Exception as e:
            await ws.send_text(json.dumps({
                "t": "o", "d": f"\r\n[error] {e}\r\n",
            }))
            return
        meta = self._qemu.meta(dev) or {}
        if cfg["console_mode"] != "aux_vty" or not meta.get("host_vty_port"):
            await ws.send_text(json.dumps({
                "t": "o",
                "d": ("\r\n真实镜像已由 KVM 启动；该镜像的串口控制台暂未接入网页终端。\r\n"
                      "可在「资源占用」查看内存/CPU，或等待后续数据面/串口阶段接入。\r\n"),
            }))
            return
        port = int(meta["host_vty_port"])
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
        except Exception as e:
            await ws.send_text(json.dumps({
                "t": "o",
                "d": f"\r\n[error] 真实镜像 VRP 控制台尚未就绪：{e}\r\n",
            }))
            return
        seen = {"data": False}

        async def pump():
            try:
                while True:
                    data = await reader.read(4096)
                    if not data:
                        break
                    if not seen["data"]:
                        seen["data"] = True
                    await ws.send_text(json.dumps({
                        "t": "o", "d": data.decode("utf-8", "replace")}))
            except Exception:
                pass
            try:
                await ws.send_text(json.dumps({"t": "x"}))
            except Exception:
                pass

        async def knock():
            for _ in range(6):
                if seen["data"]:
                    return
                try:
                    writer.write(b"\r\n")
                    await writer.drain()
                except Exception:
                    return
                await asyncio.sleep(0.6)

        read_task = asyncio.create_task(pump())
        knock_task = asyncio.create_task(knock())
        try:
            while True:
                msg = await ws.receive_text()
                try:
                    obj = json.loads(msg)
                except Exception:
                    obj = {"d": msg}
                if not isinstance(obj, dict):
                    obj = {"d": msg}
                if obj.get("t") == "i":
                    writer.write(str(obj.get("d", "")).encode())
                    await writer.drain()
        except Exception:
            pass
        finally:
            for t in (knock_task, read_task):
                t.cancel()
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def console(self, ws, dev):
        if self._is_qemu(dev):
            await self._qemu_console(ws, dev)
            return
        if dev["type"] == "switch":
            await self._switch_console(ws, dev)
            return
        if dev["type"] == "ac":
            await self._ac_console(ws, dev)
            return
        if dev["type"] in ("ap", "usg"):
            await self._soft_console(ws, dev)
            return
        if dev["type"] == "cloud":
            await ws.send_text(json.dumps({
                "t": "o",
                "d": ("\r\n云（虚拟网段）没有命令行。\r\n"
                      "双击设备打开云配置，或在设备上右键 →「属性」改端口映射。\r\n"),
            }))
            return
        if self._ensure_client() is None:
            await ws.send_text(json.dumps({
                "t": "o",
                "d": f"[demo] {dev['name']} 控制台（无 Docker，仅回显）\r\nHuawei> ",
            }))
            while True:
                msg = await ws.receive_text()
                try:
                    data = json.loads(msg).get("d", "")
                except Exception:
                    data = msg
                await ws.send_text(json.dumps({"t": "o", "d": data}))
            return

        try:
            c = self.client.containers.get(self._name(dev["id"]))
        except Exception as e:
            await ws.send_text(json.dumps({"t": "o", "d": f"\r\n[error] 设备未启动：{e}\r\n"}))
            return

        if dev["type"] != "router":
            await self._pc_console(ws, c)
            return

        style = self.router_style(dev)
        if style in ("ar", "ne"):
            label = "GE0/0/0–9 + MEth0/0/0" if style == "ar" else "GE0/7/0–9 + Eth0/0/0"
            await ws.send_text(json.dumps({
                "t": "o",
                "d": f"\r\nInfo: 界面接口按机型显示 {label}；"
                     f"镜像 CLI 内部仍是 GE3/0/x，命令行配置请用 GE3/0/x。\r\n",
            }))
        await ws.send_text(json.dumps({
            "t": "o", "d": "\r\n[等待 VRP 启动，首次约 30-60 秒...]\r\n",
        }))
        ok = await asyncio.to_thread(self._wait_port, c, VRP_PORT_HEX, 240)
        if not ok:
            logs = await asyncio.to_thread(self._diag, c, 60)
            await ws.send_text(json.dumps({
                "t": "o", "d": f"\r\n[error] VRP 未监听 20000\r\n{logs}\r\n",
            }))
            return
        ok = await asyncio.to_thread(self._wait_port, c, CONSOLE_PORT_HEX, 90)
        if not ok:
            logs = await asyncio.to_thread(self._diag, c, 60)
            await ws.send_text(json.dumps({
                "t": "o", "d": f"\r\n[error] 控制台网关未就绪（20200）\r\n{logs}\r\n",
            }))
            return

        # 官方行为：先杀掉旧 time_client_tcp，保证只有一个控制台客户端
        try:
            c.exec_run(
                ["sh", "-c", "kill -9 $(pidof time_client_tcp) 2>/dev/null; sleep 0.5; true"],
                user="root",
            )
        except Exception:
            pass

        try:
            exec_id, raw, wrapper = await asyncio.to_thread(
                self._exec_socket,
                c,
                ["/opt/svrp/bin/time_client_tcp", "1"],
                "ftpvrpv8",
                None,
                {"TERM": "xterm-256color"},
            )
        except Exception as e:
            await ws.send_text(json.dumps({
                "t": "o", "d": f"\r\n[error] 无法连接 VRP 控制台：{e}\r\n",
            }))
            return

        await self._bridge(ws, exec_id, raw, wrapper, c)

    async def _pc_console(self, ws, ctr):
        sock = "/opt/vrpv8/data/console/server.sock"
        # 同一个容器里只保留一个控制台客户端：旧会话没关干净时，
        # pc_console_client 会越积越多并抢占终端，表现就是敲命令只回显不执行。
        try:
            await asyncio.to_thread(
                ctr.exec_run,
                ["sh", "-c",
                 "pkill -9 -f pc_console_client; pkill -9 -f 'bash -i'; sleep 0.3"],
                user="root")
        except Exception:
            pass
        end = time.time() + 90
        ready = False
        while time.time() < end:
            ctr.reload()
            if ctr.status != "running":
                break
            code, _ = ctr.exec_run(["sh", "-c", f"test -S {sock}"], user="root")
            if code == 0:
                ready = True
                break
            await asyncio.sleep(1)
        if not ready:
            await ws.send_text(json.dumps({
                "t": "o", "d": "\r\n[error] PC 控制台服务未就绪\r\n",
            }))
            return
        try:
            exec_id, raw, wrapper = await asyncio.to_thread(
                self._exec_socket,
                ctr,
                # 直接用普通 bash：镜像里的 pc_console_client 起的是 bash --restricted，
                # ip/ls/ping 全都用不了。这里只借容器里的 shell，不需要它那层包装。
                ["/bin/bash", "-i"],
                "pc",
                "/home/pc",
                {"TERM": "xterm-256color", "HOME": "/home/pc", "USER": "pc",
                 "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"},
            )
        except Exception as e:
            await ws.send_text(json.dumps({"t": "o", "d": f"\r\n[error] {e}\r\n"}))
            return
        # PC 控制台先停在 “Please press Enter to continue.”，且只认 \r\n，
        # 而且子进程刚起来时写早了会被吞掉：隔一会儿补敲几次，直到它开始吐提示符。
        state = {"seen": False}

        async def knock_gate():
            for _ in range(10):
                if state["seen"]:
                    return          # 已经开始吐提示符，不再敲
                try:
                    await asyncio.to_thread(raw.sendall, b"\r\n")
                except Exception:
                    return
                await asyncio.sleep(0.6)
        gate_task = asyncio.create_task(knock_gate())
        await self._bridge(ws, exec_id, raw, wrapper, ctr, state)
