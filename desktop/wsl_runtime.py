# -*- coding: utf-8 -*-
"""Windows 端 WSL2 专用发行版运行管理器。

阶段 1（产品化预检与错误处理）新增：
- 分层环境探测：Windows、WSL 命令/版本、可选功能痕迹、重启挂起、虚拟化、
  专用发行版、内核/TIPC/KVM、Docker、后端与自检镜像；
- 结构化诊断（错误/提示代码、原因、处理步骤、详情、可复制日志）；
- 后端启动失败时给出可操作诊断，不再只有通用超时文本；
- 继续使用 ensp-clone 发行版，退出时停止设备并终止专用发行版，不调用 wsl --shutdown。
"""
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import app_paths

DEDICATED_DISTRO = "ensp-clone"
LEGACY_DISTRO = "Ubuntu-26.04"
START_BACKEND = "bash /opt/ensp-clone/scripts/start_all.sh"
DEFAULT_BASE_URL = "http://127.0.0.1:8010"
DEFAULT_KERNEL_PATH = str(app_paths.kernel_path())
DEFAULT_DIAG_DIR = str(app_paths.data_root() / "logs" / "diagnostics")
MIN_WSL_VERSION = (2, 0, 0)
MIN_WINDOWS_BUILD = 22000  # Windows 11

LAST_ERROR = {"text": "", "at": 0.0, "code": "", "diag": None}
LAST_WARNING = {"text": "", "at": 0.0, "code": "", "diag": None}

# code: (severity, title, message, action)
DIAGNOSTICS = {
    "E-WINDOWS-UNSUPPORTED": (
        "error", "Windows 版本不受支持",
        "eNSP Clone 产品化版本需要 Windows 11 x64。",
        "请在 Windows 11 x64 上运行安装器和桌面程序。",
    ),
    "E-WSL-NOT-INSTALLED": (
        "error", "未安装 WSL",
        "找不到 wsl.exe 或 Windows 上的 WSL 组件。",
        "请运行 eNSP-Clone 安装器完成 WSL 环境准备；当前阶段不会自动安装。",
    ),
    "E-WSL-FEATURE-DISABLED": (
        "error", "Windows 虚拟机平台/WSL 组件未启用",
        "缺少虚拟机平台或 WSL 所需的系统组件/服务。",
        "请以管理员身份启用“虚拟机平台”（VirtualMachinePlatform）功能，按提示重启 Windows 后再运行安装器。",
    ),
    "E-REBOOT-PENDING": (
        "error", "Windows 正在等待重启",
        "检测到功能启用或系统更新处于挂起状态，当前 WSL 不可用。",
        "请保存工作并重启 Windows，重启后重新运行安装器或桌面程序。",
    ),
    "E-WSL-UNAVAILABLE": (
        "error", "WSL 当前不可用",
        "wsl.exe 执行失败，且暂时无法归因到单一原因。",
        "请查看诊断详情中的 stderr；确认 Windows 功能、虚拟化和 WSL 服务可用后重试。",
    ),
    "E-VIRTUALIZATION-DISABLED": (
        "error", "CPU 虚拟化未开启",
        "Windows 报告硬件虚拟化不可用或 WSL 虚拟机无法启动，WSL2 需要开启虚拟化。",
        "请进入 BIOS/UEFI 开启 Intel VT-x/AMD-V（SVM），保存并重启；若在虚拟机中运行，请在宿主开启嵌套虚拟化。",
    ),
    "E-WSL-VERSION-UNSUPPORTED": (
        "error", "WSL 版本不受支持",
        "当前 WSL 版本低于最低要求 2.x 或无法读取版本信息。",
        "请运行安装器升级/安装随包提供的 WSL 2，或手动更新 WSL 后重试。",
    ),
    "E-DISTRO-MISSING": (
        "error", "专用发行版 ensp-clone 不存在",
        "找不到 eNSP Clone 专用 WSL2 发行版 ensp-clone。",
        "请先运行 eNSP-Clone-Setup 安装器完成安装；不要手动进 Ubuntu 配置。",
    ),
    "E-TIPC-UNAVAILABLE": (
        "error", "TIPC 内核能力不可用",
        "当前 WSL 内核不支持或未启用 TIPC，Docker/VRP 设备后端无法正常工作。",
        "确认 .wslconfig 的 kernel 指向 bzImage-wsl-tipc-kvm，备份配置并在获准后重启 WSL；再检查内核 CONFIG_TIPC=y。",
    ),
    "E-BACKEND-NOT-INSTALLED": (
        "error", "专用发行版缺少后端",
        "ensp-clone 内找不到 /opt/ensp-clone/app/main.py。",
        "请重新运行 eNSP-Clone-Setup 安装器修复后端部署。",
    ),
    "E-DOCKER-UNAVAILABLE": (
        "error", "Docker 服务不可用",
        "专用发行版内找不到 dockerd，或后端自检显示 Docker 未连接。",
        "请查看诊断详情中的 Docker 错误；确认专用发行版可启动并可运行 dockerd，必要时重跑安装器。",
    ),
    "E-IMAGES-MISSING": (
        "error", "缺少必需设备镜像",
        "后端自检发现 Docker 中缺少产品默认镜像。",
        "请重新运行 eNSP-Clone 安装器导入完整设备镜像包；详情中列出缺失镜像名称。",
    ),
    "W-IMAGES-MISSING": (
        "warning", "缺少必需设备镜像",
        "后端自检发现 Docker 中缺少产品默认镜像，部分设备暂时无法启动。",
        "请重新运行 eNSP-Clone 安装器导入完整设备镜像包；详情中列出缺失镜像名称。",
    ),
    "E-BACKEND-SELFCHECK": (
        "error", "后端自检未通过",
        "后端已响应，但自检存在未通过项。",
        "请查看诊断详情中的自检项；修复后重试。",
    ),
    "E-PORT-IN-USE": (
        "error", "端口 8010 被占用",
        "本机 8010 端口已有其他程序监听，阻止后端启动。",
        "请关闭占用 8010 端口的程序后重试。",
    ),
    "E-BACKEND-TIMEOUT": (
        "error", "后端启动超时",
        "在限定时间内未访问到 http://127.0.0.1:8010/api/state。",
        "请查看诊断文件中的 WSL/后端日志；确认专用发行版可启动、Docker 可启动后重试，或重新运行安装器。",
    ),
    "E-DISK-SPACE": (
        "error", "磁盘空间不足",
        "目标磁盘可用空间不足以完成安装。",
        "请释放目标磁盘空间后重试。",
    ),
    "W-KVM-UNAVAILABLE": (
        "warning", "KVM 不可用",
        "WSL 内没有 /dev/kvm；Docker/TIPC 基础设备仍可运行，但 QEMU/KVM 设备功能不可用。",
        "如需 QEMU/KVM 设备，确认 .wslconfig 的 nestedVirtualization=true、BIOS 虚拟化开启并重启 WSL；不会用 TCG 冒充 KVM。",
    ),
    "W-KERNEL-KVM-MISSING": (
        "warning", "内核未启用 KVM",
        "当前 WSL 内核配置中未发现 KVM，QEMU/KVM 设备功能不可用。",
        "请确认使用随包内核 bzImage-wsl-tipc-kvm 并重启 WSL；Docker/TIPC 设备不受影响。",
    ),
    "W-NESTED-VIRTUALIZATION": (
        "warning", "嵌套虚拟化未生效",
        "CPU 报告支持 vmx/svm 且内核包含 KVM，但 WSL 内没有 /dev/kvm。",
        "确认 .wslconfig 设置 nestedVirtualization=true，保存工作并重启 WSL；若在虚拟机内运行，还需宿主开启嵌套虚拟化。",
    ),
    "W-LEGACY-DISTRO-FALLBACK": (
        "warning", "使用旧版 Ubuntu 回退路径",
        "未找到 ensp-clone，当前回退到 Ubuntu-26.04（仅开发兼容）。",
        "请运行安装器创建专用 ensp-clone 发行版，产品环境不应依赖默认 Ubuntu。",
    ),
    "W-IMAGES-SKIPPED": (
        "warning", "未导入设备镜像",
        "安装时显式使用了 --no-images，仅适用于开发测试。",
        "产品交付前必须导入完整设备镜像。",
    ),
}


def _creationflags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _wsl_exe():
    return shutil.which("wsl.exe") or shutil.which("wsl") or ""


def _decode_wsl(data):
    """WSL 的 -l/--version 输出可能是 UTF-16LE，普通命令输出是 UTF-8。"""
    if not data:
        return ""
    if data.count(b"\x00") > max(1, len(data) // 8):
        try:
            text = data.decode("utf-16le", "replace")
        except Exception:
            text = data.decode("utf-16", "replace")
    else:
        text = data.decode("utf-8", "replace")
    return text.replace("\x00", "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")


def _run(args, timeout=15):
    exe = _wsl_exe()
    if not exe:
        return 127, "", "wsl.exe not found"
    try:
        cp = subprocess.run(
            [exe] + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, creationflags=_creationflags(),
        )
        return cp.returncode, _decode_wsl(cp.stdout), _decode_wsl(cp.stderr)
    except FileNotFoundError:
        return 127, "", "wsl.exe not found"
    except subprocess.TimeoutExpired:
        return 124, "", "wsl command timeout"
    except Exception as exc:
        return 1, "", str(exc)


def _diag_dir():
    p = Path(os.environ.get("ENSP_DIAG_DIR", DEFAULT_DIAG_DIR))
    try:
        p.mkdir(parents=True, exist_ok=True)
    except Exception:
        p = Path(os.environ.get("TEMP", os.environ.get("TMP", "."))) / "ensp-clone-diagnostics"
        try:
            p.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
    return p


def make_diag(code, message=None, action=None, details=None, title=None):
    sev, default_title, default_msg, default_act = DIAGNOSTICS.get(
        code, ("error" if str(code).startswith("E-") else "warning", code, "", "")
    )
    return {
        "code": code,
        "severity": sev,
        "title": title or default_title,
        "message": message or default_msg,
        "action": action or default_act,
        "details": details or "",
    }


def format_diag(d):
    if not isinstance(d, dict):
        return str(d)
    label = "错误代码" if d.get("severity") != "warning" else "提示代码"
    lines = ["%s: %s" % (label, d.get("code", "")), "类型: %s" % d.get("title", "")]
    if d.get("message"):
        lines.append("原因: %s" % d.get("message"))
    if d.get("action"):
        lines.append("处理: %s" % d.get("action"))
    if d.get("details"):
        detail = str(d.get("details")).strip()
        if len(detail) > 3000:
            detail = detail[:3000] + "\n...(详情已截断，完整内容见诊断日志)"
        lines.append("详情:\n" + detail)
    if d.get("log"):
        lines.append("诊断日志: %s" % d.get("log"))
    return "\n".join(lines)


def format_diag_list(items):
    return "\n\n".join(format_diag(x) for x in (items or []))


def save_diagnostic_text(text, name="last_error.txt"):
    try:
        folder = _diag_dir()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = folder / name
        with open(path, "w", encoding="utf-8") as f:
            f.write("[%s]\n%s\n" % (stamp, text))
        if name != "last_error.txt":
            hist = folder / (stamp + "-" + name)
            try:
                hist.write_text("[%s]\n%s\n" % (stamp, text), encoding="utf-8")
            except Exception:
                pass
        return str(path)
    except Exception:
        return ""


def set_last_error(diag, save=True):
    diag = dict(diag) if isinstance(diag, dict) else make_diag("E-WSL-UNAVAILABLE", details=str(diag))
    if save and not diag.get("log"):
        diag["log"] = save_diagnostic_text(format_diag(diag), "last_error.txt")
    text = format_diag(diag)
    if diag.get("log") and "诊断日志:" not in text:
        text = text + "\n诊断日志: " + diag["log"]
    LAST_ERROR.update({"text": text, "at": time.time(), "code": diag.get("code", ""), "diag": diag})
    return diag


def set_last_warning(diag, save=True):
    diag = dict(diag) if isinstance(diag, dict) else make_diag("W-KVM-UNAVAILABLE", details=str(diag))
    if save and not diag.get("log"):
        diag["log"] = save_diagnostic_text(format_diag(diag), "last_warning.txt")
    LAST_WARNING.update({"text": format_diag(diag), "at": time.time(),
                         "code": diag.get("code", ""), "diag": diag})
    return diag


def list_distros():
    rc, out, _ = _run(["-l", "-q"], timeout=10)
    if rc != 0:
        return []
    return [line.strip().strip("\ufeff") for line in out.splitlines() if line.strip()]


def distro_states():
    """返回 {发行版名: 状态字符串}，例如 {'ensp-clone': 'Running'}。"""
    rc, out, _ = _run(["-l", "-v"], timeout=10)
    if rc != 0:
        return {}
    states = {}
    for raw in out.splitlines():
        line = raw.strip()
        if not line or line.startswith("NAME "):
            continue
        if line.startswith("* "):
            line = line[2:].strip()
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        name, rest = parts
        bits = rest.split()
        state = bits[0] if bits else ""
        states[name] = state
    return states


def _select_distro(distros):
    explicit = (os.environ.get("ENSP_WSL_DISTRO") or "").strip()
    if explicit:
        return explicit, explicit == DEDICATED_DISTRO
    if DEDICATED_DISTRO in distros:
        return DEDICATED_DISTRO, True
    if os.environ.get("ENSP_WSL_REQUIRE_DEDICATED", "0") != "1" and LEGACY_DISTRO in distros:
        return LEGACY_DISTRO, False
    return DEDICATED_DISTRO, True


def resolve_distro():
    """返回 (发行版名, 是否为专用发行版)。优先 ensp-clone，兼容旧开发机回退。"""
    return _select_distro(list_distros())


def _request(path, base_url=DEFAULT_BASE_URL, method="GET", data=None, timeout=5):
    url = base_url.rstrip("/") + path
    body = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw) if raw else None


def backend_alive(base_url=DEFAULT_BASE_URL, timeout=2):
    if os.environ.get("ENSP_NO_BACKEND") == "1":
        return False
    try:
        _request("/api/state", base_url, timeout=timeout)
        return True
    except Exception:
        return False


def _port_open(host="127.0.0.1", port=8010, timeout=0.8):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        s.close()
        return True
    except Exception:
        try:
            s.close()
        except Exception:
            pass
        return False


# ---------- 分项探测 ----------

def probe_windows():
    if os.name != "nt":
        return {"is_windows": False, "build": None, "version": platform.version(), "arch": platform.machine()}
    build = None
    product = ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
            try:
                build = int(winreg.QueryValueEx(k, "CurrentBuildNumber")[0])
            except Exception:
                build = None
            try:
                product = str(winreg.QueryValueEx(k, "ProductName")[0])
            except Exception:
                product = ""
    except Exception:
        pass
    if build is None:
        try:
            build = int(platform.version().split(".")[-1])
        except Exception:
            build = None
    return {"is_windows": True, "build": build, "product": product,
            "version": platform.version(), "arch": platform.machine(),
            "is_64bit": platform.machine().lower() in ("amd64", "x86_64")}


def _reboot_pending():
    try:
        import winreg
        keys = [
            (winreg.HKEY_LOCAL_MACHINE,
             r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"),
            (winreg.HKEY_LOCAL_MACHINE,
             r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"),
        ]
        for root, path in keys:
            try:
                with winreg.OpenKey(root, path):
                    return True
            except Exception:
                pass
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SYSTEM\CurrentControlSet\Control\Session Manager") as k:
                val = winreg.QueryValueEx(k, "PendingFileRenameOperations")[0]
                if val:
                    return True
        except Exception:
            pass
    except Exception:
        pass
    return False


def probe_features():
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    paths = {
        "wsl_exe": os.path.join(sysroot, "System32", "wsl.exe"),
        "vmcompute_exe": os.path.join(sysroot, "System32", "vmcompute.exe"),
        "lxss_dir": os.path.join(sysroot, "System32", "lxss"),
        "lxcore_sys": os.path.join(sysroot, "System32", "drivers", "lxcore.sys"),
    }
    out = {
        "wsl_exe": os.path.isfile(paths["wsl_exe"]),
        "vmcompute_exe": os.path.isfile(paths["vmcompute_exe"]),
        "lxss_dir": os.path.isdir(paths["lxss_dir"]),
        "lxcore_sys": os.path.isfile(paths["lxcore_sys"]),
        "vmcompute_state": "",
    }
    try:
        cp = subprocess.run(["sc.exe", "query", "vmcompute"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=8, creationflags=_creationflags())
        txt = _decode_wsl(cp.stdout) + "\n" + _decode_wsl(cp.stderr)
        m = re.search(r"STATE\s*:\s*\d+\s+(\w+)", txt)
        if m:
            out["vmcompute_state"] = m.group(1).upper()
        elif cp.returncode != 0:
            out["vmcompute_state"] = "MISSING"
    except Exception:
        out["vmcompute_state"] = "UNKNOWN"
    return out


def probe_virtualization_wmi():
    if os.name != "nt":
        return {"ok": False, "raw": "not windows"}
    ps = (
        "$cs=Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue; "
        "$p=Get-CimInstance Win32_Processor -ErrorAction SilentlyContinue | Select-Object -First 1; "
        "Write-Output ('HYPERVISOR=' + [string]$cs.HypervisorPresent); "
        "Write-Output ('FIRMWARE=' + [string]$p.VirtualizationFirmwareEnabled); "
        "Write-Output ('SLAT=' + [string]$p.SecondLevelAddressTranslationExtensions)"
    )
    try:
        cp = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=15, creationflags=_creationflags())
        text = _decode_wsl(cp.stdout)
        res = {"ok": cp.returncode == 0, "raw": text.strip()}
        for line in text.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                key = k.strip().lower()
                val = v.strip().lower()
                if key in ("hypervisor", "firmware", "slat"):
                    res[key + "_present" if key == "hypervisor" else ("virt_firmware" if key == "firmware" else "slat")] = (val == "true")
        return res
    except Exception as exc:
        return {"ok": False, "raw": str(exc)}


def probe_wsl_version():
    rc, out, err = _run(["--version"], timeout=10)
    raw = (out + ("\n" + err if err else "")).strip()
    if rc != 0:
        return {"ok": False, "version": "", "tuple": None, "raw": raw}
    m = re.search(r"(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?", out)
    if not m:
        return {"ok": False, "version": "", "tuple": None, "raw": raw}
    parts = tuple(int(x) for x in m.groups() if x is not None)
    return {"ok": True, "version": m.group(0), "tuple": parts, "raw": raw}


def probe_wsl_list():
    rc, out, err = _run(["-l", "-q"], timeout=10)
    distros = []
    if rc == 0:
        for line in out.splitlines():
            name = line.strip().strip("\ufeff")
            if name:
                distros.append(name)
    return {"rc": rc, "out": out.strip(), "err": err.strip(), "distros": distros}


def _distro_probe_script():
    return (
        "printf 'KERNEL=%s\\n' \"$(uname -r 2>/dev/null || echo unknown)\"; "
        "printf 'KVM=%s\\n' \"$(test -e /dev/kvm && echo yes || echo no)\"; "
        "printf 'TUN=%s\\n' \"$(test -e /dev/net/tun && echo yes || echo no)\"; "
        "printf 'CPU_VIRT=%s\\n' \"$(grep -m1 -Eq '^flags.*[[:space:]](vmx|svm)([[:space:]]|$)' /proc/cpuinfo 2>/dev/null && echo yes || echo no)\"; "
        "printf 'KVM_CONFIG=%s\\n' \"$( (zcat /proc/config.gz 2>/dev/null || cat /boot/config-$(uname -r) 2>/dev/null) | grep -m1 '^CONFIG_KVM=' | cut -d= -f2 )\"; "
        "printf 'TIPC_CONFIG=%s\\n' \"$( (zcat /proc/config.gz 2>/dev/null || cat /boot/config-$(uname -r) 2>/dev/null) | grep -m1 '^CONFIG_TIPC=' | cut -d= -f2 )\"; "
        "printf 'TIPC=%s\\n' \"$(python3 -c \"import socket;s=socket.socket(30,5);s.bind((2,1888,1,0));print('ok')\" 2>/dev/null || echo no)\"; "
        "printf 'QEMU=%s\\n' \"$(command -v qemu-system-x86_64 || echo no)\"; "
        "printf 'DOCKER=%s\\n' \"$(command -v dockerd || echo no)\"; "
        "printf 'DOCKERD_RUNNING=%s\\n' \"$(pgrep -x dockerd >/dev/null 2>&1 && echo yes || echo no)\"; "
        "printf 'BACKEND=%s\\n' \"$(test -f /opt/ensp-clone/app/main.py && echo yes || echo no)\""
    )


def probe_distro(distro):
    rc, out, err = _run(
        ["-d", distro, "-u", "root", "-e", "bash", "-lc", _distro_probe_script()],
        timeout=30,
    )
    checks = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            checks[k.strip()] = v.strip()
    return {"rc": rc, "checks": checks, "stderr": err.strip()[:1000]}


def probe_backend_selfcheck(base_url=DEFAULT_BASE_URL):
    try:
        data = _request("/api/selfcheck", base_url, timeout=4)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return None


def probe_environment(deep=False, include_selfcheck=False, base_url=DEFAULT_BASE_URL):
    windows = probe_windows()
    features = probe_features() if os.name == "nt" else {}
    reboot_pending = _reboot_pending() if os.name == "nt" else False
    wsl_exe = _wsl_exe()
    wsl_version = probe_wsl_version() if wsl_exe else {"ok": False, "version": "", "tuple": None, "raw": "wsl.exe not found"}
    wsl_list = probe_wsl_list() if wsl_exe else {"rc": 127, "out": "", "err": "wsl.exe not found", "distros": []}
    distros = list(wsl_list.get("distros") or [])
    selected, dedicated = _select_distro(distros)
    probe = {
        "windows": windows,
        "wsl_exe": wsl_exe,
        "features": features,
        "reboot_pending": bool(reboot_pending),
        "wsl_version": wsl_version,
        "wsl_list": wsl_list,
        "distros": distros,
        "selected": selected,
        "selected_dedicated": dedicated,
        "backend_alive": backend_alive(base_url),
    }
    if wsl_exe and wsl_list.get("rc") != 0:
        probe["wmi"] = probe_virtualization_wmi()
    if deep and wsl_exe and wsl_list.get("rc") == 0 and selected in distros:
        probe["distro"] = probe_distro(selected)
        probe["distro_checks"] = probe["distro"]["checks"]
        probe["distro_rc"] = probe["distro"]["rc"]
        probe["distro_stderr"] = probe["distro"]["stderr"]
    if include_selfcheck and probe["backend_alive"]:
        probe["selfcheck"] = probe_backend_selfcheck(base_url)
        if probe["selfcheck"] is None:
            probe["selfcheck_error"] = "无法读取 /api/selfcheck"
    return probe


def _has_code(items, code):
    return any(isinstance(x, dict) and x.get("code") == code for x in items)


def classify_environment(probe):
    """纯分类函数：输入 probe_environment 或测试注入字典，输出结构化报告。"""
    probe = probe or {}
    errors = []
    warnings = []

    def add(list_, code, details=None, **kw):
        if not _has_code(list_, code):
            list_.append(make_diag(code, details=details, **kw))

    windows = probe.get("windows") or {}
    if os.name == "nt" and not windows.get("is_windows") and "is_windows" in windows:
        add(errors, "E-WINDOWS-UNSUPPORTED", details="windows=%r" % (windows,))
    if windows.get("is_windows"):
        build = windows.get("build")
        try:
            build_int = int(build) if build is not None else None
        except Exception:
            build_int = None
        if build_int is not None and build_int < MIN_WINDOWS_BUILD:
            add(errors, "E-WINDOWS-UNSUPPORTED",
                message="当前 Windows 内部版本 %s 低于产品最低要求 %s（Windows 11）。" % (build, MIN_WINDOWS_BUILD),
                details="product=%s version=%s arch=%s" % (windows.get("product"), windows.get("version"), windows.get("arch")))
        if not windows.get("is_64bit", True):
            add(errors, "E-WINDOWS-UNSUPPORTED", message="当前 Windows 不是 x64 架构：%s" % windows.get("arch"))

    wsl_exe = probe.get("wsl_exe")
    feat = probe.get("features") or {}
    reboot_pending = bool(probe.get("reboot_pending"))
    wsl_list = probe.get("wsl_list") or {}
    rc = wsl_list.get("rc", 0)
    list_err = (wsl_list.get("err") or "").strip()
    list_out = (wsl_list.get("out") or "").strip()

    if not wsl_exe:
        add(errors, "E-WSL-NOT-INSTALLED")
    else:
        feature_missing = bool(feat) and (
            feat.get("vmcompute_exe") is False or feat.get("lxcore_sys") is False
            or feat.get("vmcompute_state") in ("MISSING", "1060")
        )
        if rc != 0:
            if feature_missing:
                add(errors, "E-WSL-FEATURE-DISABLED",
                    details="vmcompute.exe=%s lxss=%s lxcore=%s vmcompute_state=%s" % (
                        feat.get("vmcompute_exe"), feat.get("lxss_dir"), feat.get("lxcore_sys"), feat.get("vmcompute_state")))
            if reboot_pending:
                add(errors, "E-REBOOT-PENDING")
            if not (feature_missing and _has_code(errors, "E-WSL-FEATURE-DISABLED")):
                wmi = probe.get("wmi") or {}
                err_lower = (list_err + " " + list_out).lower()
                virt_disabled = (
                    (wmi.get("hypervisor_present") is False and wmi.get("virt_firmware") is False
                     and wmi.get("slat") is False)
                    or "0x80370102" in err_lower or "virtualization" in err_lower
                    or "虚拟化" in (list_err + list_out)
                )
                if virt_disabled:
                    add(errors, "E-VIRTUALIZATION-DISABLED", details="wsl_rc=%s err=%s" % (rc, list_err[:800]))
                elif not (reboot_pending or feature_missing):
                    add(errors, "E-WSL-UNAVAILABLE",
                        details="wsl_rc=%s stderr=%s stdout=%s" % (rc, list_err[:1500], list_out[:500]))
            # WSL 不可用时不再级联报告发行版缺失
            report = _finalize(probe, errors, warnings)
            return report

        ver = probe.get("wsl_version") or {}
        if not ver.get("ok") or not ver.get("tuple"):
            add(errors, "E-WSL-VERSION-UNSUPPORTED",
                details="wsl --version 输出: %s" % str(ver.get("raw") or "")[:800])
        elif tuple(ver.get("tuple")[:3]) < MIN_WSL_VERSION:
            add(errors, "E-WSL-VERSION-UNSUPPORTED",
                message="当前 WSL 版本 %s 低于最低要求 2.0.0。" % ver.get("version"),
                details="raw=%s" % str(ver.get("raw") or "")[:500])
        if any(x.get("code") == "E-WSL-VERSION-UNSUPPORTED" for x in errors):
            report = _finalize(probe, errors, warnings)
            return report

        distros = list(probe.get("distros") or [])
        selected = probe.get("selected") or DEDICATED_DISTRO
        if selected not in distros:
            add(errors, "E-DISTRO-MISSING", details="已有发行版: %s；期望: %s" % (", ".join(distros) or "(无)", selected))
            report = _finalize(probe, errors, warnings)
            return report
        if not probe.get("selected_dedicated", selected == DEDICATED_DISTRO):
            add(warnings, "W-LEGACY-DISTRO-FALLBACK")

        checks = probe.get("distro_checks")
        if checks:
            if checks.get("TIPC") != "ok":
                add(errors, "E-TIPC-UNAVAILABLE",
                    details="kernel=%s TIPC_CONFIG=%s TIPC=%s" % (
                        checks.get("KERNEL", "?"), checks.get("TIPC_CONFIG", "?"), checks.get("TIPC", "?")))
            if checks.get("DOCKER", "no") in ("no", ""):
                add(errors, "E-DOCKER-UNAVAILABLE", details="DOCKER=%s" % checks.get("DOCKER"))
            if checks.get("BACKEND") != "yes":
                add(errors, "E-BACKEND-NOT-INSTALLED", details="BACKEND=%s" % checks.get("BACKEND"))
            if checks.get("KVM") != "yes":
                kvm_config = (checks.get("KVM_CONFIG") or "").lower()
                details = "KERNEL=%s CPU_VIRT=%s KVM_CONFIG=%s KVM=%s" % (
                    checks.get("KERNEL"), checks.get("CPU_VIRT"), checks.get("KVM_CONFIG"), checks.get("KVM"))
                if kvm_config in ("n", ""):
                    add(warnings, "W-KERNEL-KVM-MISSING", details=details)
                elif (checks.get("CPU_VIRT") or "").lower() == "yes" and kvm_config in ("y", "m"):
                    add(warnings, "W-NESTED-VIRTUALIZATION", details=details)
                else:
                    add(warnings, "W-KVM-UNAVAILABLE", details=details)

        selfcheck = probe.get("selfcheck")
        if isinstance(selfcheck, dict) and not selfcheck.get("ok", False):
            failed = [c for c in (selfcheck.get("checks") or []) if isinstance(c, dict) and not c.get("ok")]
            missing_imgs = [str(c.get("name", "")).replace("镜像 ", "", 1)
                            for c in failed if str(c.get("name", "")).startswith("镜像 ")]
            details_lines = ["%s: %s" % (c.get("name"), c.get("detail") or "未通过") for c in failed]
            details = "\n".join(details_lines)
            if missing_imgs:
                add(errors, "E-IMAGES-MISSING", message="缺少必需设备镜像: " + ", ".join(missing_imgs), details=details)
            if any(str(c.get("name", "")) == "Docker" for c in failed):
                add(errors, "E-DOCKER-UNAVAILABLE", details=details)
            others = [c for c in failed if not str(c.get("name", "")).startswith("镜像 ") and str(c.get("name", "")) != "Docker"]
            if others:
                add(errors, "E-BACKEND-SELFCHECK", details=details)

    return _finalize(probe, errors, warnings)


def _finalize(probe, errors, warnings):
    checks = probe.get("distro_checks") if isinstance(probe, dict) else None
    return {
        "ok": len(errors) == 0,
        "ready": len(errors) == 0,
        "kvm_ok": bool(checks and checks.get("KVM") == "yes"),
        "errors": errors,
        "warnings": warnings,
        "probe": probe,
    }


def format_report(report):
    lines = []
    probe = report.get("probe") or {}
    windows = probe.get("windows") or {}
    ver = probe.get("wsl_version") or {}
    lines.append("eNSP Clone 环境诊断")
    lines.append("结论: %s" % ("通过" if report.get("ok") else "存在阻断问题"))
    if windows:
        lines.append("Windows: build=%s arch=%s product=%s" % (
            windows.get("build"), windows.get("arch"), windows.get("product", "")))
    lines.append("WSL: exe=%s version=%s" % (probe.get("wsl_exe") or "未找到", ver.get("version") or "未知"))
    if probe.get("distros") is not None:
        lines.append("发行版: %s" % (", ".join(probe.get("distros") or []) or "(无)"))
    if probe.get("selected"):
        lines.append("当前选择: %s" % probe.get("selected"))
    if probe.get("distro_checks"):
        lines.append("发行版探测: " + json.dumps(probe.get("distro_checks"), ensure_ascii=False))
    if report.get("errors"):
        lines.append("\n【阻断错误】")
        for d in report["errors"]:
            lines.append(format_diag(d))
    if report.get("warnings"):
        lines.append("\n【提示/降级警告】")
        for d in report["warnings"]:
            lines.append(format_diag(d))
    if not report.get("errors") and not report.get("warnings"):
        lines.append("\n环境预检通过，未发现阻断项或警告。")
    return "\n".join(lines)


def diagnose_environment(deep=False, include_selfcheck=False, base_url=DEFAULT_BASE_URL, save=True):
    probe = probe_environment(deep=deep, include_selfcheck=include_selfcheck, base_url=base_url)
    report = classify_environment(probe)
    report["diagnostics"] = format_report(report)
    if save:
        report["report_path"] = save_diagnostic_text(report["diagnostics"], "preflight.txt")
    return report


def wait_backend(base_url=DEFAULT_BASE_URL, timeout=120):
    deadline = time.time() + timeout
    delay = 0.4
    while time.time() < deadline:
        if backend_alive(base_url, timeout=2):
            return True
        time.sleep(min(delay, max(0.05, deadline - time.time())))
        delay = min(delay * 1.35, 3.0)
    return False


def _backend_start_log():
    return str(_diag_dir() / "backend_start.log")


def start_backend(on_ok=None, base_url=DEFAULT_BASE_URL, timeout=120):
    LAST_WARNING.update({"text": "", "at": 0.0, "code": "", "diag": None})
    if os.environ.get("ENSP_NO_BACKEND") == "1":
        return False
    if backend_alive(base_url):
        if on_ok:
            on_ok()
        return True
    probe = probe_environment(deep=False, include_selfcheck=False, base_url=base_url)
    env = classify_environment(probe)
    if not env.get("ok"):
        diag = env["errors"][0] if env.get("errors") else make_diag("E-WSL-UNAVAILABLE")
        extra = "发行版探测: %s" % json.dumps(probe.get("distro_checks") or {}, ensure_ascii=False)
        if diag.get("details"):
            diag = dict(diag); diag["details"] = diag["details"] + "\n" + extra
        else:
            diag = dict(diag); diag["details"] = extra
        set_last_error(diag)
        return False
    distro = probe.get("selected") or DEDICATED_DISTRO
    try:
        log_path = _backend_start_log()
        logf = open(log_path, "ab")
    except Exception:
        logf = subprocess.DEVNULL
    try:
        subprocess.Popen(
            [_wsl_exe(), "-d", distro, "-u", "root", "-e", "bash", "-lc", START_BACKEND],
            stdout=logf, stderr=logf,
            creationflags=_creationflags(),
        )
    except Exception as exc:
        try:
            if hasattr(logf, "close"):
                logf.close()
        except Exception:
            pass
        set_last_error(make_diag("E-WSL-UNAVAILABLE", message="启动 WSL 发行版失败: %s" % exc,
                                 details="distro=%s" % distro))
        return False
    finally:
        try:
            if hasattr(logf, "close"):
                logf.close()
        except Exception:
            pass
    if wait_backend(base_url, timeout=timeout):
        if on_ok:
            on_ok()
        # 后端可访问后再检查镜像/自检；不阻断已可用的后端，但留下明确警告
        try:
            sc = probe_backend_selfcheck(base_url)
            if isinstance(sc, dict) and not sc.get("ok", False):
                probe2 = dict(probe)
                probe2["selfcheck"] = sc
                rep2 = classify_environment(probe2)
                if rep2.get("errors"):
                    d0 = rep2["errors"][0]
                    if d0.get("code") == "E-IMAGES-MISSING":
                        d = make_diag("W-IMAGES-MISSING", message=d0.get("message"), details=d0.get("details"))
                    else:
                        d = dict(d0); d["severity"] = "warning"
                    set_last_warning(d)
                elif rep2.get("warnings"):
                    set_last_warning(rep2["warnings"][0])
        except Exception:
            pass
        return True
    # 超时：判断端口占用、收集日志并给结构化诊断
    details = []
    details.append("发行版: %s" % distro)
    details.append("后端启动日志: %s" % _backend_start_log())
    try:
        if os.path.exists(_backend_start_log()):
            with open(_backend_start_log(), "rb") as f:
                tail = f.read()[-1200:].decode("utf-8", "replace")
            if tail.strip():
                details.append("后端启动日志末尾:\n" + tail.strip())
    except Exception:
        pass
    try:
        rc, out, err = _run(["-d", distro, "-u", "root", "-e", "bash", "-lc",
                             "tail -20 /var/log/ensp-clone.log 2>/dev/null; "
                             "printf '\\n---DOCKER---\\n'; docker info >/dev/null 2>&1 && echo DOCKER_OK || echo DOCKER_FAIL"],
                            timeout=12)
        if out.strip() or err.strip():
            details.append("发行版内日志:\n" + (out.strip() + ("\n" + err.strip() if err.strip() else ""))[:1600])
    except Exception:
        pass
    if _port_open("127.0.0.1", 8010) and not backend_alive(base_url, timeout=1):
        diag = make_diag("E-PORT-IN-USE", details="\n".join(details))
    else:
        # 超时后做一次深层探测，若发现 TIPC/KVM/镜像等根因，优先返回根因
        try:
            deep = diagnose_environment(deep=True, include_selfcheck=False, base_url=base_url, save=False)
        except Exception:
            deep = {"errors": [], "warnings": []}
        root = None
        if deep.get("errors"):
            root = dict(deep["errors"][0])
        if root is not None:
            root["details"] = (root.get("details") or "") + "\n后端启动日志与发行版日志:\n" + "\n".join(details)
            diag = root
        else:
            diag = make_diag("E-BACKEND-TIMEOUT", details="\n".join(details))
    set_last_error(diag)
    return False


def start_backend_async(on_ok=None, on_fail=None, base_url=DEFAULT_BASE_URL, timeout=120, on_warn=None):
    if os.environ.get("ENSP_NO_BACKEND") == "1":
        return None
    started_at = time.time()
    def worker():
        ok = start_backend(on_ok=on_ok, base_url=base_url, timeout=timeout)
        if not ok and on_fail:
            try:
                on_fail(LAST_ERROR.get("text") or "后端启动失败")
            except Exception:
                pass
        elif ok and on_warn and LAST_WARNING.get("at", 0) >= started_at and LAST_WARNING.get("text"):
            try:
                on_warn(LAST_WARNING.get("text"))
            except Exception:
                pass
    t = threading.Thread(target=worker, daemon=True)
    t.start()
    return t


def terminate_distro(distro=None):
    if distro is None:
        distro, dedicated = resolve_distro()
        if not dedicated:
            return {"terminated": False, "reason": "legacy distro not terminated", "distro": distro}
    if distro not in list_distros():
        return {"terminated": False, "reason": "distro not found", "distro": distro}
    rc, out, err = _run(["--terminate", distro], timeout=30)
    state = distro_states().get(distro, "unknown")
    return {"terminated": rc == 0 and state.lower() != "running", "rc": rc,
            "distro": distro, "state": state, "stderr": err.strip()}


def stop_all_and_terminate(base_url=DEFAULT_BASE_URL, timeout=60, terminate=True):
    """应用退出闭环：POST /api/stop-all，然后终止专用发行版。"""
    result = {"stop_all": None, "terminate": None, "distro": None}
    if backend_alive(base_url, timeout=2):
        try:
            result["stop_all"] = _request("/api/stop-all", base_url, "POST", {}, timeout=timeout)
        except Exception as exc:
            result["stop_all"] = {"error": str(exc)}
    distro, dedicated = resolve_distro()
    result["distro"] = distro
    result["dedicated"] = dedicated
    if terminate and dedicated:
        result["terminate"] = terminate_distro(distro)
    else:
        result["terminate"] = {"terminated": False, "reason": "not dedicated or disabled"}
    return result


def preflight():
    """兼容既有调用：深层探测专用发行版并返回结构化报告。"""
    probe = probe_environment(deep=True, include_selfcheck=False)
    report = classify_environment(probe)
    diag_text = format_report(report)
    report_path = save_diagnostic_text(diag_text, "preflight.txt")
    out = {
        "dedicated_present": DEDICATED_DISTRO in (probe.get("distros") or []),
        "distros": distro_states() or {d: "" for d in (probe.get("distros") or [])},
        "selected": probe.get("selected"),
        "selected_is_dedicated": bool(probe.get("selected_dedicated")),
        "backend_alive": bool(probe.get("backend_alive")),
        "ok": report["ok"],
        "ready": report["ok"],
        "kvm_ok": report["kvm_ok"],
        "errors": report["errors"],
        "warnings": report["warnings"],
        "diagnostics": diag_text,
        "report_path": report_path,
    }
    if probe.get("distro_checks"):
        out["distro_checks"] = probe["distro_checks"]
        out["distro_check_rc"] = probe.get("distro_rc", 0)
    elif probe.get("distro_stderr"):
        out["distro_check_stderr"] = probe["distro_stderr"]
    return out


def _read_text_any(path):
    p = Path(path)
    if not p.is_file():
        return ""
    data = p.read_bytes()
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", "replace").replace("\r\n", "\n").replace("\r", "\n")
    if data.count(b"\x00") > 8:
        return data.decode("utf-16le", "replace").replace("\r\n", "\n").replace("\r", "\n")
    return data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def merge_wslconfig(path, updates, backup=True, dry_run=False):
    """只更新 [wsl2] 段内的指定键，保留其他段、注释和未知键；写前备份。

    updates 例：{"kernel": r"D:\\path\\to\\bzImage-wsl-tipc-kvm",
                 "nestedVirtualization": "true"}
    返回 dict(changed, backup, path, text)。
    """
    p = Path(path)
    original = _read_text_any(p)
    lines = original.split("\n") if original else []
    if lines and lines[-1] == "":
        lines = lines[:-1]
    section = None
    found_section = False
    out = []
    pending = {}
    for k, v in updates.items():
        key = str(k)
        val = str(v)
        if key.lower() == "kernel":
            # .wslconfig 的 INI 解析需要双反斜杠路径；先归一化再转义
            while "\\\\" in val:
                val = val.replace("\\\\", "\\")
            val = val.replace("\\", "\\\\")
        pending[key] = val
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if section == "wsl2" and pending:
                for k, v in list(pending.items()):
                    out.append("%s=%s" % (k, v))
                    pending.pop(k)
            section = stripped[1:-1].strip().lower()
            if section == "wsl2":
                found_section = True
            out.append(line)
            continue
        if section == "wsl2" and stripped and not stripped.startswith(("#", ";")):
            m = re.match(r"^\s*([^=:#]+?)\s*=\s*(.*)$", line)
            if m:
                key = m.group(1).strip()
                lk = key.lower()
                for want in list(pending):
                    if lk == want.lower():
                        out.append("%s=%s" % (want, pending.pop(want)))
                        break
                else:
                    out.append(line)
                continue
        out.append(line)
    if section == "wsl2" and pending:
        for k, v in pending.items():
            out.append("%s=%s" % (k, v))
            pending.pop(k)
    if not found_section and pending:
        if out and out[-1].strip() != "":
            out.append("")
        out.append("[wsl2]")
        for k, v in pending.items():
            out.append("%s=%s" % (k, v))
    new_text = "\n".join(out) + "\n" if out else ""
    changed = new_text != original
    backup_path = ""
    if changed and not dry_run:
        if backup and p.exists():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            bpath = p.with_name(p.name + ".bak-" + stamp)
            n = 1
            while bpath.exists():
                bpath = p.with_name(p.name + ".bak-%s-%d" % (stamp, n))
                n += 1
            bpath.write_bytes(p.read_bytes())
            backup_path = str(bpath)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(new_text, encoding="utf-8", newline="\r\n")
    return {"changed": changed, "backup": backup_path, "path": str(p), "text": new_text}
