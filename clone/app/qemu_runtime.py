# -*- coding: utf-8 -*-
"""QEMU/KVM 真实镜像运行适配器（目录清单、启停、资源统计、内存准入接入点）。

只负责真实镜像进程的生命周期与主机侧资源统计；不接管 veth/拓扑数据面。
清单文件：``clone/app/qemu_images.json``，可用 ``ENS_CLONE_QEMU_ROOT``
覆盖镜像根目录（默认 ``/var/lib/ensp-clone/qemu-images``）。

CE/S6800 的镜像首次启动会改写被 ``/etc/data/cfgfile.list`` 跟踪的 ftp 配置，
第二次挂旧 overlay 启动会被镜像内的完整性校验 ``halt``；因此 CE 固定
``overlay_policy=fresh``，每次启动创建新 overlay，停机后删除。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

MANIFEST_PATH = Path(__file__).resolve().with_name("qemu_images.json")
DEFAULT_ROOT = "/var/lib/ensp-clone/qemu-images"
SERIAL_PROMPT_RE = re.compile(rb"<huawei>", re.I)

VALID_CONSOLE_MODES = ("aux_vty", "serial_console")
VALID_BOOT_MODES = ("kernel", "disk")
VALID_OVERLAY_POLICIES = ("fresh", "persistent")


class QemuConfigError(RuntimeError):
    """清单或镜像配置不合法。"""


class QemuStartError(RuntimeError):
    """真实镜像启动失败（包含可读中文原因）。"""


def _env_root():
    return (os.getenv("ENS_CLONE_QEMU_ROOT") or "").strip()


def _manifest_path():
    p = (os.getenv("ENS_CLONE_QEMU_MANIFEST") or "").strip()
    return Path(p).expanduser() if p else MANIFEST_PATH


def _abs_path(root: Path, value: str) -> Path:
    p = Path(str(value or "").strip()).expanduser()
    return p if p.is_absolute() else (root / p)


def _validate_image(key: str, raw: dict, root: Path) -> dict:
    if not isinstance(raw, dict):
        raise QemuConfigError("%s 配置必须是对象" % key)
    cfg = dict(raw)
    cfg["key"] = key
    cfg["root_dir"] = str(root)
    label = str(cfg.get("label") or key).strip()
    cfg["label"] = label
    cfg["color"] = str(cfg.get("color") or "#4f8cff")
    cfg["ram"] = str(cfg.get("ram") or "真实镜像")
    cfg["boot_mode"] = str(cfg.get("boot_mode") or "disk")
    cfg["console_mode"] = str(cfg.get("console_mode") or "aux_vty")
    cfg["overlay_policy"] = str(cfg.get("overlay_policy") or "fresh")
    if cfg["boot_mode"] not in VALID_BOOT_MODES:
        raise QemuConfigError("%s boot_mode 非法：%r" % (key, cfg["boot_mode"]))
    if cfg["console_mode"] not in VALID_CONSOLE_MODES:
        raise QemuConfigError("%s console_mode 非法：%r" % (
            key, cfg["console_mode"]))
    if cfg["overlay_policy"] not in VALID_OVERLAY_POLICIES:
        raise QemuConfigError("%s overlay_policy 非法：%r" % (
            key, cfg["overlay_policy"]))
    for field in ("mem_mb", "mem_budget_mb", "smp", "nics",
                  "startup_timeout_s"):
        try:
            cfg[field] = int(cfg.get(field))
        except Exception:
            raise QemuConfigError("%s 的 %s 必须是整数" % (key, field))
    if cfg["mem_mb"] <= 0 or cfg["mem_budget_mb"] <= 0:
        raise QemuConfigError("%s 内存配置必须大于 0" % key)
    if cfg["smp"] <= 0 or cfg["nics"] < 0 or cfg["startup_timeout_s"] <= 0:
        raise QemuConfigError("%s 的 smp/nics/startup_timeout_s 非法" % key)
    cfg["base_image_path"] = str(_abs_path(root, cfg.get("base_image") or ""))
    if not cfg.get("base_image"):
        raise QemuConfigError("%s 缺 base_image" % key)
    cfg["kernel_path"] = ""
    cfg["initrd_path"] = ""
    if cfg["boot_mode"] == "kernel":
        if not cfg.get("kernel") or not cfg.get("initrd"):
            raise QemuConfigError("%s 内核启动模式必须配置 kernel/initrd" % key)
        cfg["kernel_path"] = str(_abs_path(root, cfg["kernel"]))
        cfg["initrd_path"] = str(_abs_path(root, cfg["initrd"]))
        cfg["append"] = str(cfg.get("append") or
                            "root=/dev/sda1 rw console=ttyS0")
    if cfg["console_mode"] == "aux_vty":
        try:
            cfg["vty_port"] = int(cfg.get("vty_port") or 20000)
        except Exception:
            raise QemuConfigError("%s vty_port 必须是整数" % key)
        if not 1 <= cfg["vty_port"] <= 65535:
            raise QemuConfigError("%s vty_port 越界" % key)
    return cfg


def load_images() -> dict:
    """读取并校验清单；路径已解析为绝对路径，不检查文件是否存在。"""
    path = _manifest_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        raise QemuConfigError("QEMU 镜像清单无法读取（%s）：%s" % (path, e))
    if not isinstance(raw, dict) or raw.get("schema") != 1:
        raise QemuConfigError("QEMU 镜像清单 schema 必须为 1")
    root_value = _env_root() or str(raw.get("root_dir") or DEFAULT_ROOT)
    root = Path(root_value).expanduser()
    images = raw.get("images")
    if not isinstance(images, dict) or not images:
        raise QemuConfigError("QEMU 镜像清单缺少 images")
    out = {}
    for key, item in images.items():
        out[str(key)] = _validate_image(str(key), item, root)
    return out


def catalog_entries() -> dict:
    """给 ``catalog.CATALOG`` 用的元数据（不含接口命名，由 Profile 同步）。"""
    out = {}
    for key, cfg in load_images().items():
        out[key] = {
            "label": cfg["label"],
            "image": None,
            "ports": 10,
            "port_base": 0,
            "if_prefix": "",
            "color": cfg["color"],
            "ram": cfg["ram"],
            "mem_limit": None,
            "mem_budget_mb": int(cfg["mem_budget_mb"]),
            "host_only": False,
            "qemu": True,
            "no_data_plane": True,
        }
    return out


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def _read_tail(path: Path, limit: int = 65536) -> bytes:
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            if size > limit:
                f.seek(size - limit)
            return f.read()
    except OSError:
        return b""


def _proc_cpu_ticks(pid: int):
    try:
        stat = Path("/proc/%d/stat" % int(pid)).read_text(
            encoding="ascii", errors="replace")
        rest = stat.rsplit(")", 1)[1].split()
        return int(rest[11]) + int(rest[12])
    except Exception:
        return None


def _proc_cmdline(pid: int) -> bytes:
    try:
        return Path("/proc/%d/cmdline" % int(pid)).read_bytes()
    except OSError:
        return b""


def _pid_matches(pid: int, marker: str) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    cmd = _proc_cmdline(pid)
    if cmd and marker.encode() not in cmd:
        return False
    return True


def _qmp_request(path: str, commands, timeout: float = 8.0):
    """向 QMP unix socket 顺序发命令；返回最后一次响应。"""
    deadline = time.time() + timeout
    sock = None
    while time.time() < deadline:
        if os.path.exists(path):
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(timeout)
                sock.connect(path)
                break
            except OSError:
                try:
                    sock.close()
                except Exception:
                    pass
                sock = None
        time.sleep(0.05)
    if sock is None:
        raise QemuStartError("QMP 连接超时：%s" % path)
    try:
        f = sock.makefile("rwb", buffering=0)
        greeting = f.readline()
        if not greeting:
            raise QemuStartError("QMP 空响应")
        last = None
        for cmd in commands:
            f.write((json.dumps({"execute": cmd}) + "\n").encode())
            while True:
                line = f.readline()
                if not line:
                    raise QemuStartError("QMP 连接提前关闭（%s）" % cmd)
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if "error" in obj:
                    raise QemuStartError("QMP %s 失败：%s" % (
                        cmd, obj.get("error")))
                if "return" in obj:
                    last = obj
                    break
        return last
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _tail_text(path: Path, limit: int = 500) -> str:
    data = _read_tail(path, limit)
    return data.decode("utf-8", "replace").strip()


class QemuManager:
    """每台真实镜像设备的 QEMU 进程管理（按 dev_id 隔离目录/socket/overlay）。"""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.run_root = self.data_dir / "qemu"
        self._lock = threading.RLock()
        self._procs = {}
        self._stopping = set()
        self._cpu_state = {}

    # ---------- 配置/路径 ----------
    def images(self):
        return load_images()

    def config(self, dev):
        images = self.images()
        dtype = (dev or {}).get("type")
        if dtype not in images:
            raise QemuConfigError("未登记的 QEMU 设备类型：%s" % dtype)
        return images[dtype]

    def dev_dir(self, dev):
        return self.run_root / str(dev["id"])

    def meta_path(self, dev):
        return self.dev_dir(dev) / "instance.json"

    def overlay_path(self, dev, cfg=None):
        cfg = cfg or self.config(dev)
        suffix = ".qcow2"
        return self.dev_dir(dev) / ("overlay" + suffix)

    def error_path(self, dev):
        return self.dev_dir(dev) / "last_error.txt"

    def serial_log(self, dev):
        return self.dev_dir(dev) / "serial0.log"

    def qemu_stderr_path(self, dev):
        return self.dev_dir(dev) / "qemu.stderr.log"

    def _marker(self, dev):
        return "ensp-qemu-%s" % dev["id"]

    def _read_meta(self, dev):
        try:
            data = json.loads(self.meta_path(dev).read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("type") == dev.get("type"):
                return data
        except Exception:
            pass
        return None

    def _write_meta(self, dev, meta):
        p = self.meta_path(dev)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(p)

    def _clear_error(self, dev):
        try:
            self.error_path(dev).unlink()
        except OSError:
            pass

    def mark_error(self, dev, text):
        try:
            p = self.error_path(dev)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(text).strip() + "\n", encoding="utf-8")
        except OSError:
            pass

    def last_error(self, dev):
        try:
            return self.error_path(dev).read_text(
                encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""

    def _remove_runtime_files(self, dev, cfg=None, remove_overlay=None):
        if cfg is None:
            try:
                cfg = self.config(dev)
            except Exception:
                cfg = {"overlay_policy": "fresh"}
        if remove_overlay is None:
            remove_overlay = cfg.get("overlay_policy") == "fresh"
        for name in ("qmp.sock", "serial0.sock", "serial1.sock",
                     "serial2.sock", "ready.flag"):
            try:
                (self.dev_dir(dev) / name).unlink()
            except OSError:
                pass
        if remove_overlay:
            try:
                self.overlay_path(dev, cfg).unlink()
            except OSError:
                pass
        try:
            self.meta_path(dev).unlink()
        except OSError:
            pass

    # ---------- 进程状态 ----------
    def alive(self, dev):
        with self._lock:
            proc = self._procs.get(dev.get("id"))
            if proc is not None and proc.poll() is None:
                return True
            meta = self._read_meta(dev)
            if not meta:
                return False
            pid = int(meta.get("pid") or 0)
            return _pid_matches(pid, self._marker(dev))

    def status(self, dev):
        return "running" if self.alive(dev) else "stopped"

    def meta(self, dev):
        if not self.alive(dev):
            return None
        return self._read_meta(dev)

    def _dead_error(self, dev, meta=None):
        """进程非正常退出时写入可读错误（-9 专门提示内存压力）。"""
        did = dev.get("id")
        proc = self._procs.get(did)
        rc = None
        if proc is not None:
            rc = proc.poll()
        if rc == -9:
            msg = ("真实镜像进程被系统内存压力终止（SIGKILL/-9）。"
                   "请先停止其他真实镜像设备，或增加 WSL 内存后重试。")
        elif rc is not None and rc != 0:
            msg = ("真实镜像进程异常退出（退出码 %s）。请查看日志：%s"
                   % (rc, self.qemu_stderr_path(dev)))
        elif meta is not None:
            msg = ("真实镜像进程已退出。日志：%s"
                   % self.qemu_stderr_path(dev))
        else:
            msg = ""
        if msg and not self.last_error(dev):
            self.mark_error(dev, msg)
        return msg

    def _write_ready_flag(self, dev):
        flag = self.dev_dir(dev) / "ready.flag"
        try:
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text(str(int(time.time())), encoding="ascii")
        except OSError:
            pass

    def _probe_ready(self, dev, cfg, meta):
        flag = self.dev_dir(dev) / "ready.flag"
        if cfg["console_mode"] == "aux_vty":
            # hostfwd 的宿主端端口在 QEMU 启动瞬间就已经监听，不能只靠
            # TCP connect 成功就判就绪；必须真的从 VRP CLI 拿到提示符。
            if flag.is_file():
                return True
            port = int(meta.get("host_vty_port") or 0)
            if port <= 0:
                return False
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.settimeout(0.25)
                s.connect(("127.0.0.1", port))
                end = time.monotonic() + 2.0
                nudge = 0.0
                buf = b""
                while time.monotonic() < end:
                    now = time.monotonic()
                    if now >= nudge:
                        s.sendall(b"\r\n")
                        nudge = now + 0.6
                    try:
                        chunk = s.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk
                    if b"<huawei>" in buf.lower():
                        self._write_ready_flag(dev)
                        return True
                return False
            except OSError:
                return False
            finally:
                try:
                    s.close()
                except Exception:
                    pass
        # serial_console：S5700 需要串口输入才会吐提示符，连上串口 socket
        # 周期敲回车并从返回内容确认 <Huawei>；看到后落 ready.flag。
        if flag.is_file():
            return True
        sock_path = str(self.dev_dir(dev) / "serial0.sock")
        if not os.path.exists(sock_path):
            if SERIAL_PROMPT_RE.search(_read_tail(self.serial_log(dev))):
                self._write_ready_flag(dev)
                return True
            return False
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(0.25)
            s.connect(sock_path)
            end = time.monotonic() + 2.0
            nudge = 0.0
            buf = b""
            while time.monotonic() < end:
                now = time.monotonic()
                if now >= nudge:
                    try:
                        s.sendall(b"\r\n")
                    except OSError:
                        break
                    nudge = now + 0.6
                try:
                    chunk = s.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                if b"<huawei>" in buf.lower():
                    try:
                        self.serial_log(dev).parent.mkdir(parents=True,
                                                         exist_ok=True)
                        with self.serial_log(dev).open("ab") as f:
                            f.write(buf)
                    except OSError:
                        pass
                    self._write_ready_flag(dev)
                    return True
            if SERIAL_PROMPT_RE.search(_read_tail(self.serial_log(dev))):
                self._write_ready_flag(dev)
                return True
            return False
        except OSError:
            if SERIAL_PROMPT_RE.search(_read_tail(self.serial_log(dev))):
                self._write_ready_flag(dev)
                return True
            return False
        finally:
            try:
                s.close()
            except Exception:
                pass

    # ---------- 启动 ----------
    def _validate_assets(self, dev, cfg):
        missing = []
        if not os.path.isfile(cfg["base_image_path"]):
            missing.append("基础镜像 %s" % cfg["base_image_path"])
        if cfg["boot_mode"] == "kernel":
            if not os.path.isfile(cfg["kernel_path"]):
                missing.append("内核 %s" % cfg["kernel_path"])
            if not os.path.isfile(cfg["initrd_path"]):
                missing.append("initrd %s" % cfg["initrd_path"])
        if missing:
            raise QemuStartError(
                "真实镜像资源缺失：%s。请将镜像资源放到 %s"
                "（可用 ENS_CLONE_QEMU_ROOT 指定目录）。"
                % ("；".join(missing), cfg["root_dir"]))
        if not shutil.which("qemu-system-x86_64"):
            raise QemuStartError("未找到 qemu-system-x86_64，无法启动真实镜像")
        if not shutil.which("qemu-img"):
            raise QemuStartError("未找到 qemu-img，无法创建临时磁盘")
        if not os.path.exists("/dev/kvm") or not os.access("/dev/kvm", os.R_OK | os.W_OK):
            raise QemuStartError(
                "KVM 不可用（/dev/kvm 不存在或无权限），真实镜像必须使用 KVM 加速")

    def build_cmd(self, dev, cfg, overlay: Path, vty_host_port=None):
        """构造 QEMU 命令行（独立函数便于单元测试和审计）。"""
        dev_dir = self.dev_dir(dev)
        qmp = dev_dir / "qmp.sock"
        cmd = [
            "qemu-system-x86_64", "-name", self._marker(dev),
            "-machine", "pc", "-accel", "kvm", "-cpu", "host",
            "-smp", str(cfg["smp"]), "-m", str(cfg["mem_mb"]),
            "-nodefaults", "-no-user-config",
            "-drive", "file=%s,format=qcow2,if=ide,index=0,media=disk" % overlay,
            "-boot", "order=c",
        ]
        if cfg["boot_mode"] == "kernel":
            cmd += ["-kernel", cfg["kernel_path"],
                    "-initrd", cfg["initrd_path"],
                    "-append", cfg["append"]]
        elif cfg.get("uuid"):
            cmd += ["-uuid", str(cfg["uuid"])]
        if cfg["nics"] == 0:
            cmd += ["-nic", "none"]
        else:
            for i in range(cfg["nics"]):
                nd = "user,id=n%d,restrict=on,ipv6=off" % i
                if i == 0 and cfg["console_mode"] == "aux_vty" and vty_host_port:
                    nd += ",hostfwd=tcp:127.0.0.1:%d-:%d" % (
                        int(vty_host_port), int(cfg["vty_port"]))
                cmd += ["-netdev", nd, "-device", "e1000,netdev=n%d" % i]
        cmd += ["-display", "none", "-S"]
        if cfg["console_mode"] == "aux_vty":
            for n in (0, 1, 2):
                cmd += ["-serial",
                        "unix:%s,server=on,wait=off"
                        % (dev_dir / ("serial%d.sock" % n))]
        else:
            cmd += ["-serial", "unix:%s,server=on,wait=off"
                    % (dev_dir / "serial0.sock")]
        cmd += [
            "-parallel", "none", "-monitor", "none",
            "-qmp", "unix:%s,server=on,wait=off" % qmp,
            "-D", str(dev_dir / "qemu-debug.log"), "-d", "guest_errors",
            "-sandbox", "on,obsolete=deny", "-no-reboot",
        ]
        return cmd

    def start(self, dev):
        with self._lock:
            did = dev.get("id")
            cfg = self.config(dev)
            if self.alive(dev):
                return self._read_meta(dev) or {}
            # 清理上次异常残留（不影响日志）
            self._remove_runtime_files(dev, cfg)
            self._procs.pop(did, None)
            self._clear_error(dev)
            self._validate_assets(dev, cfg)
            dev_dir = self.dev_dir(dev)
            dev_dir.mkdir(parents=True, exist_ok=True)
            overlay = self.overlay_path(dev, cfg)
            try:
                r = subprocess.run(
                    ["qemu-img", "create", "-f", "qcow2", "-F", "qcow2",
                     "-b", str(Path(cfg["base_image_path"]).resolve()),
                     str(overlay)],
                    capture_output=True, text=True, timeout=60)
            except Exception as e:
                raise QemuStartError("创建临时磁盘失败：%s" % e)
            if r.returncode != 0:
                try:
                    overlay.unlink()
                except OSError:
                    pass
                detail = (r.stderr or r.stdout or "").strip()
                raise QemuStartError("创建临时磁盘失败：%s" % detail[:300])
            vty_host_port = None
            if cfg["console_mode"] == "aux_vty":
                vty_host_port = _free_port()
            cmd = self.build_cmd(dev, cfg, overlay, vty_host_port)
            with open(dev_dir / "qemu.stdout.log", "wb") as out_f, \
                    open(dev_dir / "qemu.stderr.log", "wb") as err_f:
                try:
                    proc = subprocess.Popen(
                        cmd, stdin=subprocess.DEVNULL, stdout=out_f,
                        stderr=err_f, start_new_session=True)
                except Exception as e:
                    self._remove_runtime_files(dev, cfg)
                    raise QemuStartError("启动 QEMU 失败：%s" % e)
            self._procs[did] = proc
            qmp = str(dev_dir / "qmp.sock")
            try:
                _qmp_request(qmp, ["qmp_capabilities", "cont"], timeout=15)
            except Exception as e:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=3)
                except Exception:
                    pass
                self._procs.pop(did, None)
                detail = _tail_text(self.qemu_stderr_path(dev), 400)
                self._remove_runtime_files(dev, cfg)
                raise QemuStartError(
                    "QEMU 控制通道启动失败：%s%s" % (
                        e, ("；" + detail) if detail else ""))
            meta = {
                "version": 1,
                "dev_id": did,
                "type": dev["type"],
                "pid": proc.pid,
                "started_at": time.time(),
                "started_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "host_vty_port": vty_host_port,
                "overlay": str(overlay),
                "overlay_policy": cfg["overlay_policy"],
                "console_mode": cfg["console_mode"],
            }
            self._write_meta(dev, meta)
            ticks = _proc_cpu_ticks(proc.pid)
            if ticks is not None:
                self._cpu_state[(did, proc.pid)] = (ticks, time.monotonic())
            return meta

    # ---------- 停止/删除 ----------
    def stop(self, dev):
        with self._lock:
            did = dev.get("id")
            try:
                cfg = self.config(dev)
            except QemuConfigError:
                cfg = {"overlay_policy": "fresh"}
            meta = self._read_meta(dev)
            proc = self._procs.get(did)
            pid = int((meta or {}).get("pid") or (proc.pid if proc else 0))
            self._stopping.add(did)
            try:
                running = ((proc.poll() is None) if proc is not None else
                           (bool(pid) and _pid_matches(pid, self._marker(dev))))
                if running:
                    qmp = str(self.dev_dir(dev) / "qmp.sock")
                    try:
                        _qmp_request(qmp, ["qmp_capabilities", "quit"], timeout=4)
                    except Exception:
                        pass
                    end = time.time() + 8
                    while time.time() < end:
                        if proc is not None:
                            if proc.poll() is not None:
                                break
                        elif not pid or not _pid_matches(pid, self._marker(dev)):
                            break
                        time.sleep(0.1)
                    still = (proc.poll() is None) if proc is not None else (
                        bool(pid) and _pid_matches(pid, self._marker(dev)))
                    if still:
                        try:
                            os.killpg(os.getpgid(pid), signal.SIGTERM)
                        except Exception:
                            try:
                                os.kill(pid, signal.SIGTERM)
                            except Exception:
                                pass
                        time.sleep(1)
                        still = (proc.poll() is None) if proc is not None else (
                            bool(pid) and _pid_matches(pid, self._marker(dev)))
                    if still and pid:
                        try:
                            os.killpg(os.getpgid(pid), signal.SIGKILL)
                        except Exception:
                            try:
                                os.kill(pid, signal.SIGKILL)
                            except Exception:
                                pass
                if proc is not None:
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        pass
                self._procs.pop(did, None)
                self._remove_runtime_files(dev, cfg)
                self._clear_error(dev)
                self._cpu_state.pop(did, None)
            finally:
                self._stopping.discard(did)

    def remove(self, dev):
        self.stop(dev)
        shutil.rmtree(self.dev_dir(dev), ignore_errors=True)

    # ---------- 健康/统计/日志 ----------
    def health(self, dev):
        pid = 0
        out = {"id": dev.get("id"), "name": dev.get("name"),
               "type": dev.get("type"), "container": "none",
               "vrp": False, "ready": False, "ports": 0, "qemu": True}
        cfg = None
        try:
            cfg = self.config(dev)
        except Exception as e:
            out["error"] = str(e)
            return out
        with self._lock:
            meta = self._read_meta(dev)
            proc = self._procs.get(dev.get("id"))
            alive = bool(
                (proc is not None and proc.poll() is None)
                or (meta and _pid_matches(int(meta.get("pid") or 0),
                                          self._marker(dev))))
            if alive:
                try:
                    out["container"] = "running"
                    ready = self._probe_ready(dev, cfg, meta or {})
                    out["vrp"] = ready
                    out["ready"] = ready
                    out["qemu_pid"] = int((meta or {}).get("pid") or
                                          (proc.pid if proc else 0))
                    out["host_vty_port"] = (meta or {}).get("host_vty_port")
                    if ready:
                        self._clear_error(dev)
                    return out
                except Exception as e:
                    out["error"] = str(e)
            # 进程不在：如果是异常退出，写/读可读错误；正常 stop 后无 error
            if meta and dev.get("id") not in self._stopping:
                self._dead_error(dev, meta)
                try:
                    p = Path(meta.get("overlay") or self.overlay_path(dev, cfg))
                    p.unlink()
                except OSError:
                    pass
                for name in ("meta", "flag"):
                    try:
                        if name == "meta":
                            self.meta_path(dev).unlink()
                        else:
                            (self.dev_dir(dev) / "ready.flag").unlink()
                    except OSError:
                        pass
                self._procs.pop(dev.get("id"), None)
                out["container"] = "exited"
            elif dev.get("id") in self._procs:
                self._dead_error(dev)
                out["container"] = "exited"
            err = self.last_error(dev)
            if err:
                out["error"] = err
            return out

    def stats(self, dev):
        out = {"mem": 0, "cpu": 0.0}
        pid = 0
        meta = self._read_meta(dev)
        if meta:
            candidate = int(meta.get("pid") or 0)
            if _pid_matches(candidate, self._marker(dev)):
                pid = candidate
        if not pid:
            proc = self._procs.get(dev.get("id"))
            if proc is not None and proc.poll() is None:
                pid = proc.pid
        if not pid:
            return out
        try:
            text = Path("/proc/%d/status" % pid).read_text(
                encoding="ascii", errors="replace")
            m = re.search(r"^VmRSS:\s+(\d+)\s+kB", text, re.M)
            if m:
                out["mem"] = int(m.group(1)) * 1024
        except OSError:
            pass
        try:
            ticks = _proc_cpu_ticks(pid)
            if ticks is None:
                return out
            hz = None
            try:
                hz = os.sysconf("SC_CLK_TCK")
            except Exception:
                hz = 100
            now = time.monotonic()
            key = (dev.get("id"), pid)
            prev = self._cpu_state.get(key)
            self._cpu_state[key] = (ticks, now)
            if prev and now > prev[1]:
                out["cpu"] = round(
                    max(0.0, (ticks - prev[0]) / float(hz) / (now - prev[1]) * 100.0),
                    1)
        except Exception:
            pass
        return out

    def write_config(self, dev, text):
        p = self.dev_dir(dev) / "startup.cfg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text or "", encoding="utf-8")

    def read_config(self, dev):
        p = self.dev_dir(dev) / "startup.cfg"
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def log_text(self, dev):
        parts = []
        for name in ("startup.cfg", "last_error.txt", "qemu.stderr.log",
                     "qemu.stdout.log"):
            p = self.dev_dir(dev) / name
            if p.is_file():
                txt = _tail_text(p, 4096)
                if txt:
                    parts.append("== %s ==\n%s" % (name, txt))
        return "\n".join(parts)
