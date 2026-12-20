# -*- coding: utf-8 -*-
"""V2 §11.4：长时间会话内存增长（目标 ≤ 5%）。

模拟控制台的真实负载：解析、?、Tab 循环，按固定间隔记录 RSS。
默认跑 8 小时，结果写 docs/baselines/soak_result.json。

用法：
    python tools/soak_test.py                       # 8 小时
    python tools/soak_test.py --hours 0.01 --interval 2   # 冒烟
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLONE = os.path.join(ROOT, "clone")
TREE = os.path.join(CLONE, "vrp_cmdtree")
for p in (CLONE, TREE):
    if p not in sys.path:
        sys.path.insert(0, p)

import psutil  # noqa: E402

from app.cli_candidates import build_candidates          # noqa: E402
from app.cli_help_tree import HELP_STORE                  # noqa: E402
from app.cli_position import FixedViewProvider, PositionResolver  # noqa: E402
from app.cli_providers import default_registry            # noqa: E402

SAMPLES = [
    ("user", "display vlan 10"),
    ("user", "display current-configuration"),
    ("system", "interface GE1/0/1"),
    ("system", "vlan batch 10 20 30 40"),
    ("system", "port link-type tr"),
    ("system", "dhcp select "),
]


def _rss_mb():
    return psutil.Process().memory_info().rss / (1024 * 1024)


def _keep_awake(on=True):
    """长跑期间阻止系统休眠；上一次跑到 2h39m 被系统掐断，没有完成证据。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def run(hours=8.0, interval=60.0, out=None):
    tree = HELP_STORE.load_for_model("S5700")
    resolvers = {v: PositionResolver(FixedViewProvider(tree.views[v]))
                 for v in ("user", "system") if v in tree.views}
    reg = default_registry()
    deadline = time.time() + hours * 3600
    samples = []
    started = time.time()
    _keep_awake(True)
    path = out or os.path.join(ROOT, "docs", "baselines", "soak_result.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)

    def snapshot(final=False):
        """每轮落盘一次，进程被杀也留得下已有样本。"""
        first = statistics.median([s["rss_mb"] for s in samples[:3]])
        last = statistics.median([s["rss_mb"] for s in samples[-3:]])
        growth = ((last - first) / first * 100) if first else 0.0
        return {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "hours": hours,
            "interval_s": interval,
            "samples_count": len(samples),
            "rss_first_mb": round(first, 2),
            "rss_last_mb": round(last, 2),
            "growth_pct": round(growth, 2),
            "target_pct": 5.0,
            # 口径是「增长」：内存回落不算失败；只有上涨超过 5% 才拦。
            "pass": growth <= 5.0,
            "complete": final,
            "samples": samples,
        }

    while True:
        t0 = time.time()
        # 一轮负载：每个样本做解析 + help + tab
        for view, text in SAMPLES:
            pos = resolvers[view].resolve(text, None, view)
            build_candidates(pos, None, "help", reg)
            build_candidates(pos, None, "tab", reg)
        samples.append({
            "at": round(time.time() - started, 1),
            "rss_mb": round(_rss_mb(), 2),
            "round_ms": round((time.time() - t0) * 1000, 2),
        })
        done = time.time() >= deadline
        with open(path, "w", encoding="utf-8") as f:
            json.dump(snapshot(final=done), f, ensure_ascii=False, indent=2)
        if done:
            break
        time.sleep(max(0.5, interval))
    _keep_awake(False)
    return snapshot(final=True), path


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="长跑内存测试")
    ap.add_argument("--hours", type=float, default=8.0)
    ap.add_argument("--interval", type=float, default=60.0, help="采样间隔秒")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    result, path = run(args.hours, args.interval, args.out)
    print("时长 %.2f h，采样 %d 次" % (result["hours"], result["samples_count"]))
    print("RSS %.1f -> %.1f MB，增长 %.2f%%（目标 ≤ 5%%）"
          % (result["rss_first_mb"], result["rss_last_mb"],
             result["growth_pct"]))
    print("结果：%s" % ("PASS" if result["pass"] else "FAIL"))
    print("已写入：%s" % path)
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
