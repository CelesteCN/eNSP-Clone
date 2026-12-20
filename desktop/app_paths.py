# -*- coding: utf-8 -*-
"""Windows 端安装/数据路径解析。

优先级：
1. 环境变量覆盖（测试或高级排障用）：
   ENSP_CLONE_DATA_DIR / ENSP_CLONE_INSTALL_DIR / ENSP_CLONE_STATE_FILE /
   ENSP_CLONE_KERNEL_PATH；
2. 安装器写入的 wsl/install-state.ini（install_dir / user_data_dir / kernel_file）；
3. 冻结程序（<installDir>\\app\\eNSP-Clone.exe）按 exe 位置推导安装目录；
4. 开发源码默认 D:\\ensp（D 盘存在时），否则回退到
   %LOCALAPPDATA%\\eNSP-Clone，保证只有 C 盘的 Windows 也能运行。
"""
import os
import sys
from pathlib import Path

FALLBACK_NAME = "eNSP-Clone"


def _read_state():
    candidates = []
    env_state = os.environ.get("ENSP_CLONE_STATE_FILE", "").strip()
    if env_state:
        candidates.append(Path(env_state))
    env_inst = os.environ.get("ENSP_CLONE_INSTALL_DIR", "").strip()
    if env_inst:
        candidates.append(Path(env_inst) / "wsl" / "install-state.ini")
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir.parent / "wsl" / "install-state.ini")
        candidates.append(exe_dir / "install-state.ini")
    else:
        here = Path(__file__).resolve().parent
        candidates.append(here.parent / "wsl" / "install-state.ini")
    for p in candidates:
        try:
            if not p.is_file():
                continue
            out = {}
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
            if out:
                return out
        except Exception:
            continue
    return {}


def install_dir():
    env = os.environ.get("ENSP_CLONE_INSTALL_DIR", "").strip()
    if env:
        return Path(env)
    st = _read_state()
    v = st.get("install_dir", "").strip()
    if v:
        return Path(v)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent.parent
    return Path(__file__).resolve().parent.parent


def _fallback_root():
    if os.name == "nt" and Path("D:\\").is_dir():
        return Path(r"D:\ensp")
    base = os.environ.get("LOCALAPPDATA", "").strip()
    if base:
        return Path(base) / FALLBACK_NAME
    return Path.home() / "AppData" / "Local" / FALLBACK_NAME


def data_root():
    env = os.environ.get("ENSP_CLONE_DATA_DIR", "").strip()
    if env:
        return Path(env)
    st = _read_state()
    v = st.get("user_data_dir", "").strip()
    if v:
        return Path(v)
    return _fallback_root()


def kernel_path():
    env = os.environ.get("ENSP_CLONE_KERNEL_PATH", "").strip()
    if env:
        return Path(env)
    st = _read_state()
    v = st.get("kernel_file", "").strip()
    if v:
        return Path(v)
    return install_dir() / "wsl" / "bzImage-wsl-tipc-kvm"
