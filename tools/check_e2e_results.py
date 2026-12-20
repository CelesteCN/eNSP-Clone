# -*- coding: utf-8 -*-
"""M7：校验已归档的 E2E 验收结果（V2 §11.6 / §12.5 机检证据）。

要求：
  * docs/reports/e2e_results/summary.json 记录连续 3 次（或 --min-runs）通过；
  * 每次运行的 run_N.json 均 passed=true、errors 为空，且 E2E-1/E2E-2 关键断言齐全；
  * aux_regression.json 通过，覆盖拓扑联动/断线重连/配置导入/删链路。

用法：python tools/check_e2e_results.py [--dir docs/reports/e2e_results]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DIR = os.path.join(ROOT, "docs", "reports", "e2e_results")
REQUIRED_CODES = ("PARAM_INVALID", "SEMANTIC_NOT_FOUND", "PERMISSION_DENIED")
REQUIRED_AUX = ("topology_link_and_ports", "ws_disconnect_reconnect_state_persisted",
                "scenario_export_import", "scenario_invalid_version_rejected",
                "link_delete_updates_topology")


def check(directory=DEFAULT_DIR, min_runs=3):
    errors = []
    d = Path(directory)
    sp = d / "summary.json"
    if not sp.exists():
        return ["缺 E2E 总结：%s" % sp]
    try:
        summary = json.loads(sp.read_text(encoding="utf-8"))
    except Exception as e:
        return ["summary.json 无法解析：%s" % e]
    if summary.get("schema") != 1:
        errors.append("summary.schema 必须为 1")
    runs = int(summary.get("runs") or 0)
    if runs < min_runs:
        errors.append("E2E 运行次数不足：%d < %d" % (runs, min_runs))
    if summary.get("passed_runs") != runs:
        errors.append("E2E 通过次数 %s != 运行次数 %d"
                      % (summary.get("passed_runs"), runs))
    if summary.get("consecutive_passed") is not True:
        errors.append("E2E 未声明连续通过")
    for i in range(1, runs + 1):
        rp = d / ("run_%d.json" % i)
        if not rp.exists():
            errors.append("缺运行证据：%s" % rp.name)
            continue
        try:
            r = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as e:
            errors.append("%s 无法解析：%s" % (rp.name, e))
            continue
        if r.get("passed") is not True or r.get("errors"):
            errors.append("%s 未通过：%s" % (rp.name, r.get("errors")))
        e1 = r.get("e2e1") or {}
        if not str(e1.get("ar_version") or "").startswith("VRP (R) software"):
            errors.append("%s 缺真实镜像 display version 证据" % rp.name)
        if "0.00% packet loss" not in str(e1.get("ar_ping") or ""):
            errors.append("%s 缺 AR ping 通证据" % rp.name)
        if len(e1.get("config_model") or []) < 6:
            errors.append("%s 缺完整配置模型断言" % rp.name)
        ports = e1.get("ports") or {}
        for side in ("switch", "router"):
            if not (ports.get(side) or {}).get("up"):
                errors.append("%s 接口 %s 未记录 up" % (rp.name, side))
        e2 = r.get("e2e2") or {}
        for key, code in (("illegal_vlan", "PARAM_INVALID"),
                          ("missing_interface", "SEMANTIC_NOT_FOUND"),
                          ("low_privilege", "PERMISSION_DENIED")):
            if (e2.get(key) or {}).get("code") != code:
                errors.append("%s 缺 E2E-2 %s/%s 证据" % (rp.name, key, code))
    ap = d / "aux_regression.json"
    if not ap.exists():
        errors.append("缺辅助回归证据：aux_regression.json")
    else:
        try:
            aux = json.loads(ap.read_text(encoding="utf-8"))
            if aux.get("passed") is not True or aux.get("errors"):
                errors.append("aux_regression.json 未通过")
            got = set(aux.get("checks") or [])
            for c in REQUIRED_AUX:
                if c not in got:
                    errors.append("aux_regression 缺检查项：%s" % c)
        except Exception as e:
            errors.append("aux_regression.json 无法解析：%s" % e)
    return errors


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="E2E 结果机检")
    ap.add_argument("--dir", default=DEFAULT_DIR)
    ap.add_argument("--min-runs", type=int, default=3)
    args = ap.parse_args(argv)
    errors = check(args.dir, args.min_runs)
    if errors:
        print("E2E 结果门禁阻断 %d 条：" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("E2E 结果门禁通过（连续运行、错误码、拓扑/重连/导入证据齐全）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
