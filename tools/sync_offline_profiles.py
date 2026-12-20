# -*- coding: utf-8 -*-
"""DEF-009 / M8：把桌面端离线兜底表同步为 Profile 生成物。

桌面端不能 import 后端 app 包（打包后独立运行），因此由本工具从
``clone/app/profiles.json`` / ``catalog.CATALOG`` 生成
``desktop/offline_profiles.json``，桌面端启动时只读这一份文件；
``--check`` 用于 CI 门禁，发现桌面端离线表与 Profile 漂移即阻断。

用法：
    python tools/sync_offline_profiles.py           # 校验（默认）
    python tools/sync_offline_profiles.py --write   # 重新生成
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLONE = os.path.join(ROOT, "clone")
if CLONE not in sys.path:
    sys.path.insert(0, CLONE)

from app import catalog, profiles  # noqa: E402

DESKTOP_PATH = Path(ROOT) / "desktop" / "offline_profiles.json"

# UI 展示文案（只影响显示名，接口名/端口数/前缀全部来自 Profile）。
CATALOG_LABELS = {
    "router": "NE40E 路由器",
    "switch": "ENSP-LSW 交换机",
    "cloud": "云（虚拟桥接）",
    "pc": "PC 终端",
    "ap": "AP 无线接入点",
    "ac": "AC 无线控制器",
    "usg": "USG 防火墙",
    "sta": "STA 无线终端",
    "qemu_ne40e": "NE40E 路由器（真实镜像）",
    "qemu_ce": "CE6800/S6800 交换机（真实镜像）",
    "qemu_s5700": "S5700 交换机（真实镜像）",
}

# 图标 -> (Profile id, 带外/管理口列表)。Profile 提供前缀/起始号/端口数。
ICON_PROFILES = {
    "ce": ("ce6800", ["MEth0/0/0"]),
    "s": ("s5700", ["MEth0/0/0"]),
    "ar": ("ar6700", ["MEth0/0/0"]),
    "usg": ("usg6000f", ["MEth0/0/0"]),
    "ne": ("ne40e", ["Eth0/0/0"]),
    "ac": ("ac6605", []),
    "pc_client": ("terminal_pc", []),
    "pc_server": ("terminal_pc", []),
    "pc_dual": ("terminal_pc", []),
    "sta": ("terminal_sta", []),
    "ap": ("airengine_9700", []),
    "cloud": ("cloud", []),
    "hub": ("cloud", []),
}


def expected_data() -> dict:
    reg = profiles.registry()
    cat = {}
    for key, old in catalog.CATALOG.items():
        prof = reg.for_device_type(key) or reg.for_model(key)
        if prof is None:
            raise SystemExit("设备类型 %s 没有 Profile" % key)
        cat[key] = {
            "label": CATALOG_LABELS.get(key, str(old.get("label") or "")),
            "ports": int(old.get("ports")),
            "if_prefix": str(old.get("if_prefix") or ""),
            "port_base": int(old.get("port_base") or 0),
            "first_index": int(old.get("first_index", 0)),
            "profile_id": prof.profile_id,
        }
    iface = {}
    for icon, (pid, extra) in ICON_PROFILES.items():
        prof = reg.get(pid)
        if prof is None or not prof.interface_naming:
            raise SystemExit("图标 %s 的 Profile %s 不存在或缺 interface_naming"
                             % (icon, pid))
        n = prof.interface_naming
        first = int(n["first_index"])
        count = int(n["count"])
        last = first + count - 1 if count > 0 else first - 1
        iface[icon] = [str(n["prefix"]), first, last, list(extra)]
    return {
        "schema": 1,
        "source": "clone/app/profiles.json",
        "generated_by": "tools/sync_offline_profiles.py",
        "catalog": cat,
        "iface_spec": iface,
    }


def check(path: Path = DESKTOP_PATH):
    errors = []
    want = expected_data()
    if not Path(path).exists():
        return ["缺桌面端离线 Profile 文件：%s" % path]
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:
        return ["桌面端离线 Profile 文件无法解析：%s" % e]
    if got != want:
        for key in ("schema", "source", "generated_by", "catalog",
                    "iface_spec"):
            if got.get(key) != want.get(key):
                errors.append("字段 %s 与 Profile 生成结果不一致" % key)
        if not errors:
            errors.append("离线 Profile 文件与 Profile 生成结果不一致")
    return errors


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="同步桌面端离线 Profile（DEF-009）")
    ap.add_argument("--write", action="store_true", help="重新生成离线文件")
    args = ap.parse_args(argv)
    want = expected_data()
    if args.write:
        DESKTOP_PATH.write_text(
            json.dumps(want, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print("已写入：%s（catalog %d 项，iface %d 项）" % (
            DESKTOP_PATH, len(want["catalog"]), len(want["iface_spec"])))
    errors = check()
    if errors:
        print("桌面端离线 Profile 门禁阻断 %d 条：" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("桌面端离线 Profile 与 Profile 生成结果一致（catalog %d，iface %d）" % (
        len(want["catalog"]), len(want["iface_spec"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
