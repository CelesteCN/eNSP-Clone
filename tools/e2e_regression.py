# -*- coding: utf-8 -*-
"""M7 端到端回归补充：断线重连、配置导入、拓扑联动（V2 §11.1）。

使用隔离 WSL 后端（不启动真实路由器，仅软件交换机），覆盖：
  * API + WebSocket 配置与状态一致；
  * WebSocket 断开重连后配置保留；
  * 场景导出 / 导入（含非法版本拒绝且不破坏现有拓扑）；
  * 拓扑连线联动（端口 peer / up 状态、删链路）。

输出 JSON 可用 tools/check_e2e_results.py 校验。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools.e2e_acceptance import (WSConsole, _cleanup_wsl, _extract_config,
                                   _start_ws_backend, http_json)


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def run(port: int, tag: str):
    started = time.time()
    res = {"run_id": tag, "started_at": _now(), "passed": False,
           "checks": [], "errors": [], "details": {}}
    dev_ids, data_dir, log_path, base = [], "", "", ""
    try:
        base, data_dir, log_path = _start_ws_backend(port, tag)
        _s, a = http_json(base, "POST", "/api/devices",
                          {"type": "switch", "icon": "s", "x": 100, "y": 100})
        dev_ids.append(a["id"])
        _s, b = http_json(base, "POST", "/api/devices",
                          {"type": "switch", "icon": "s", "x": 300, "y": 100})
        dev_ids.append(b["id"])
        _s, link = http_json(base, "POST", "/api/links",
                             {"a": a["id"], "a_port": 0, "b": b["id"], "b_port": 0})
        _s, started_all = http_json(base, "POST", "/api/start-all")
        if not started_all.get("ok"):
            raise RuntimeError("start-all 失败：%s" % started_all)
        _s, state = http_json(base, "GET", "/api/state")
        if len(state["topology"]["links"]) != 1:
            raise RuntimeError("拓扑连线未保存")
        _s, aports = http_json(base, "GET", "/api/devices/%s/ports" % a["id"])
        p0 = next((p for p in aports["ports"] if p["port"] == 0), {})
        if p0.get("peer") != b["name"] or p0.get("up") is not True:
            raise RuntimeError("拓扑端口联动异常：%s" % p0)
        res["checks"].append("topology_link_and_ports")
        # WS 配置后断开重连
        ws = WSConsole("ws://127.0.0.1:%d/ws/console/%s" % (port, a["id"]))
        ws.wait_prompt(timeout=10, minimum=0.5)
        for cmd in ("system-view", "vlan 10", "quit",
                    "interface GE1/0/1", "port link-type access",
                    "port default vlan 10", "quit"):
            out, rc = ws.command(cmd, timeout=6)
            if rc != 0:
                raise RuntimeError("配置命令失败 %s: %r" % (cmd, out[-300:]))
        # 模拟异常断开：直接关闭底层 socket 再重连
        try:
            ws.ws.close()
        except Exception:
            pass
        ws2 = WSConsole("ws://127.0.0.1:%d/ws/console/%s" % (port, a["id"]))
        ws2.wait_prompt(timeout=10, minimum=0.5)
        disp, rc = ws2.command("display current-configuration", timeout=6)
        if rc != 0:
            raise RuntimeError("重连后 display 失败：%r" % disp[-300:])
        _s, cfg = http_json(base, "GET", "/api/devices/%s/config" % a["id"])
        ok, block, _want = _extract_config(disp, cfg["text"])
        if not ok or "vlan batch 10" not in cfg["text"]:
            raise RuntimeError("断线重连后配置未保留：%s" % cfg["text"])
        res["checks"].append("ws_disconnect_reconnect_state_persisted")
        ws2.close()
        # 场景导出 / 导入
        _s, exported = http_json(base, "GET", "/api/scenario/export")
        if exported.get("version") != 1 or len(exported.get("devices", [])) != 2 \
                or len(exported.get("links", [])) != 1:
            raise RuntimeError("场景导出内容异常")
        for d in exported["devices"]:
            if d["id"] == a["id"]:
                d["config"] = ("#\nsysname SW-IMPORT\n#\nvlan batch 10 20\n"
                               "#\nreturn\n")
        _s, imported = http_json(base, "POST", "/api/scenario/import", exported)
        if not imported.get("ok"):
            raise RuntimeError("场景导入失败：%s" % imported)
        _s, cfg_a = http_json(base, "GET", "/api/devices/%s/config" % a["id"])
        _s, state2 = http_json(base, "GET", "/api/state")
        if "SW-IMPORT" not in cfg_a["text"] or "vlan batch 10 20" not in cfg_a["text"]:
            raise RuntimeError("导入配置未生效：%s" % cfg_a["text"])
        if len(state2["topology"]["links"]) != 1:
            raise RuntimeError("导入后拓扑连线丢失")
        res["checks"].append("scenario_export_import")
        # 非法场景版本必须拒绝且不破坏现有拓扑/配置
        before_state = json.dumps(state2["topology"], sort_keys=True)
        try:
            http_json(base, "POST", "/api/scenario/import", {"version": 99})
            raise RuntimeError("非法场景版本未被拒绝")
        except RuntimeError as e:
            if "HTTP POST /api/scenario/import -> 400" not in str(e):
                raise
        _s, state3 = http_json(base, "GET", "/api/state")
        if json.dumps(state3["topology"], sort_keys=True) != before_state:
            raise RuntimeError("非法导入破坏了现有拓扑")
        res["checks"].append("scenario_invalid_version_rejected")
        # 删除链路联动（场景导入会重建 link id，使用当前拓扑中的 id）
        cur_links = state3["topology"]["links"]
        if not cur_links:
            raise RuntimeError("导入后缺少链路 id")
        _s, deleted = http_json(base, "DELETE", "/api/links/%s" % cur_links[0]["id"])
        _s, state4 = http_json(base, "GET", "/api/state")
        if state4["topology"]["links"]:
            raise RuntimeError("删除链路后拓扑仍有连线")
        res["checks"].append("link_delete_updates_topology")
        res["passed"] = True
    except Exception as e:
        res["errors"].append("%s: %s" % (type(e).__name__, e))
    finally:
        for did in list(dev_ids):
            try:
                if base:
                    http_json(base, "DELETE", "/api/devices/%s" % did, timeout=5)
            except Exception:
                pass
        if data_dir:
            _cleanup_wsl(data_dir, port, dev_ids, log_path)
        res["ended_at"] = _now()
        res["duration_s"] = round(time.time() - started, 1)
    return res


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="E2E 补充回归")
    ap.add_argument("--port", type=int, default=8061)
    ap.add_argument("--tag", default="aux")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    res = run(args.port, args.tag)
    print("辅助 E2E 回归：%s（%.1fs，检查 %d 项）%s"
          % ("PASS" if res["passed"] else "FAIL", res["duration_s"],
             len(res["checks"]), "; ".join(res["errors"])))
    if args.out:
        Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
