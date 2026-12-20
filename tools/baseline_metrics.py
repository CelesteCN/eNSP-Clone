# -*- coding: utf-8 -*-
"""M0：采集 V2 基线 §11.4 的性能数字，归档到 docs/baselines/。

指标（对应 V2 §11.4 表格）：
    1. 命令树加载时间（冷启动）：新建 TreeStore，加载「基础树 + 设备族」，20 次取中位数
    2. 命令树常驻内存：加载 9 棵树后的 RSS 增量
    3. 单次解析 P95：PositionResolver 解析 1 万次
    4. Help 查询 P95：build_candidates(mode=help) 1 万次
    5. Tab 补全 P95：build_candidates(mode=tab) 1 万次
    6. 20 台设备同进程常驻内存：20 个 DeviceCLI，LRU=4

用法：
    python tools/baseline_metrics.py             # 采集并写 docs/baselines/
    python tools/baseline_metrics.py --quick     # 样本减半，仅自测脚本
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
import tracemalloc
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
from vrp_cmdtree.bridge import DeviceCLI                 # noqa: E402
from vrp_cmdtree.loader import TreeStore                 # noqa: E402

BASE = "_base"
FAMILIES = ["ar", "ne", "s", "ce", "usg", "ac", "ap", "terminal"]
# 20 台设备的型号，覆盖 9 棵树
DEVICES_20 = [
    "AR6700", "AR6700", "NE40E", "NE40E",
    "S5700", "S5700", "S5700", "S5700", "S5700", "S5700",
    "CE6800", "CE6800",
    "USG6000F-E", "USG6000F-E",
    "AC6605", "AC6605", "AC6605", "AC6605",
    "AirEngine 9700", "PC-CLIENT",
]

# (视图, 输入)。视图要和命令真实所在视图一致，否则测到的是错误路径。
PARSE_SAMPLES = [
    ("user", ""), ("user", "d"), ("user", "display"), ("user", "display "),
    ("user", "display vlan"), ("user", "display vlan 10"),
    ("user", "display current-configuration"), ("user", "quit"),
    ("system", "system-view"), ("system", "interface"),
    ("system", "interface GigabitEthernet1/0/1"),
    ("system", "interface GE1/0/1"), ("system", "vlan 10"),
    ("system", "vlan batch 10 20 30"), ("system", "port link-type "),
    ("system", "port link-type tr"), ("system", "ip address 10.1.1.1 24"),
    ("system", "dhcp select "), ("system", "ssid-profile name huawei"),
    ("system", "undo port-isolate enable"),
]


def _store(families=None, max_cached=4):
    store = TreeStore(os.path.join(TREE, "cmdtree"), max_cached=max_cached)
    families = families or [BASE] + FAMILIES
    for fam in families:
        store.load(fam)
    return store


def _p95(values):
    if not values:
        return 0.0
    return statistics.quantiles(values, n=100)[94]


def _rss_mb():
    return psutil.Process().memory_info().rss / (1024 * 1024)


def measure(quick=False):
    runs = 10 if quick else 20
    loops = 5000 if quick else 10000

    # ---- 1. 冷启动：每次新建 store，加载基础树 + 一个族 ----
    cold = {}
    for fam in FAMILIES:
        times = []
        for _ in range(runs):
            t0 = time.perf_counter()
            store = TreeStore(os.path.join(TREE, "cmdtree"), max_cached=2)
            store.load(BASE)
            store.load(fam)
            times.append((time.perf_counter() - t0) * 1000)
        cold[fam] = {"median_ms": round(statistics.median(times), 2),
                     "max_ms": round(max(times), 2),
                     "samples": len(times)}
    all_cold = sorted(v["median_ms"] for v in cold.values())

    # ---- 2. 常驻内存：9 棵树全部加载 ----
    before = _rss_mb()
    tracemalloc.start()
    store_all = _store(max_cached=64)
    tree_nodes = sum(store_all.load(f).size() for f in [BASE] + FAMILIES)
    tree_trace = tracemalloc.get_traced_memory()[0] / (1024 * 1024)
    tracemalloc.stop()
    tree_rss = _rss_mb() - before

    # ---- 3/4/5. 解析 / Help / Tab（走控制台真正用的 help 树） ----
    s_tree = HELP_STORE.load_for_model("S5700")
    registry = default_registry()
    resolvers = {v: PositionResolver(FixedViewProvider(s_tree.views.get(v)))
                 for v in ("user", "system") if v in s_tree.views}
    # 基线自检：样本必须真的落在树上，否则测到的只是空转
    probe = resolvers["user"].resolve("display vlan 10", None, "user")
    if probe.kind != "slot" or probe.root is None:
        raise SystemExit("基线自检失败：display vlan 10 没有命中参数位，测量无效")
    probe2 = resolvers["system"].resolve("interface ", None, "system")
    _, cand2 = build_candidates(probe2, None, "help", registry)
    if not cand2:
        raise SystemExit("基线自检失败：interface 空格后没有候选，测量无效")

    def bench(fn, n):
        for i in range(200):          # 预热
            fn(*PARSE_SAMPLES[i % len(PARSE_SAMPLES)])
        vals = []
        t_all0 = time.perf_counter()
        for i in range(n):
            view, text = PARSE_SAMPLES[i % len(PARSE_SAMPLES)]
            t0 = time.perf_counter()
            fn(view, text)
            vals.append((time.perf_counter() - t0) * 1000)
        total = (time.perf_counter() - t_all0) * 1000
        return {
            "p50_ms": round(statistics.median(vals), 4),
            "p95_ms": round(_p95(vals), 4),
            "total_ms": round(total, 1),
            "iterations": n,
        }

    def do_parse(view, text):
        resolvers[view].resolve(text, None, view)

    def do_help(view, text):
        pos = resolvers[view].resolve(text, None, view)
        build_candidates(pos, None, "help", registry)

    def do_tab(view, text):
        pos = resolvers[view].resolve(text, None, view)
        build_candidates(pos, None, "tab", registry)

    parse = bench(do_parse, loops)
    help_q = bench(do_help, loops)
    tab = bench(do_tab, loops)

    # ---- 6. 20 台设备 ----
    before = _rss_mb()
    tracemalloc.start()
    clis = [DeviceCLI(TreeStore(os.path.join(TREE, "cmdtree"), max_cached=4),
                      model=m) for m in DEVICES_20]
    dev20_trace = tracemalloc.get_traced_memory()[0] / (1024 * 1024)
    tracemalloc.stop()
    dev20_rss = _rss_mb() - before
    del clis

    result = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "environment": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "cpu": platform.processor() or platform.machine(),
            "root": ROOT,
        },
        "runs_per_scenario": runs,
        "loops": loops,
        "metrics": {
            "cold_load_ms": {
                "per_family": cold,
                "median_of_medians_ms": round(statistics.median(all_cold), 2),
                "max_median_ms": round(max(all_cold), 2),
            },
            "tree_resident_mb": round(max(tree_rss, tree_trace), 2),
            "tree_resident_rss_mb": round(tree_rss, 2),
            "tree_resident_tracemalloc_mb": round(tree_trace, 2),
            "tree_nodes_total": tree_nodes,
            "parse_ms": parse,
            "help_ms": help_q,
            "tab_ms": tab,
            "devices_20_rss_mb": round(max(dev20_rss, dev20_trace), 2),
            "devices_20_rss_raw_mb": round(dev20_rss, 2),
            "devices_20_tracemalloc_mb": round(dev20_trace, 2),
            "soak_8h_growth": "pending",
        },
    }
    return result


def render(result):
    m = result["metrics"]
    e = result["environment"]
    cold = m["cold_load_ms"]
    rows = [
        ("命令树加载（冷启动，基础树+单族）",
         f"中位 {cold['median_of_medians_ms']:.2f} ms / 最慢族 {cold['max_median_ms']:.2f} ms",
         "≤ 2.0 s"),
        ("命令树常驻内存（9 棵树）",
         f"{m['tree_resident_mb']:.1f} MB / {m['tree_nodes_total']} 节点",
         "≤ 80 MB"),
        ("单次解析 P95",
         f"{m['parse_ms']['p95_ms']:.3f} ms（{m['parse_ms']['iterations']} 次）",
         "≤ 5 ms"),
        ("Help 查询 P95",
         f"{m['help_ms']['p95_ms']:.3f} ms",
         "≤ 20 ms"),
        ("Tab 补全 P95",
         f"{m['tab_ms']['p95_ms']:.3f} ms",
         "≤ 20 ms"),
        ("20 台设备同进程常驻",
         f"{m['devices_20_rss_mb']:.1f} MB（LRU=4）",
         "≤ 400 MB"),
        ("8 小时会话内存增长",
         "待长跑（tools/soak_test.py）",
         "≤ 5%"),
    ]
    lines = [
        "# 性能基线（M0）",
        "",
        f"采集时间：{result['generated_at']}　样本：{result['runs_per_scenario']} 次/场景，"
        f"解析等各 {result['loops']} 次",
        "",
        f"环境：{e['platform']}，Python {e['python']}",
        "",
        "| 指标 | 实测 | 目标 |",
        "|---|---|---|",
    ]
    lines += [f"| {a} | {b} | {c} |" for a, b, c in rows]
    lines += [
        "",
        "## 各设备族冷启动中位数",
        "",
        "| 族 | 中位数 ms | 最大 ms |",
        "|---|---|---|",
    ]
    for fam, v in cold["per_family"].items():
        lines.append(f"| {fam} | {v['median_ms']:.2f} | {v['max_ms']:.2f} |")
    lines += [
        "",
        "## 结论",
        "",
        "本次为 M0 补测，目标值取自 V2 §11.4（ADR-011，状态 Proposed，"
        "负责人确认前只作参考）。判定规则：基线归档前只做「不劣于本次补测」的相对判定。",
        "",
        "原始数据：`docs/baselines/perf_baseline.json`。",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="采集 M0 性能基线")
    ap.add_argument("--quick", action="store_true", help="降低样本量，自测用")
    ap.add_argument("--out-dir", default=os.path.join(ROOT, "docs", "baselines"))
    args = ap.parse_args(argv)

    result = measure(quick=args.quick)
    os.makedirs(args.out_dir, exist_ok=True)
    jp = os.path.join(args.out_dir, "perf_baseline.json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    mp = os.path.join(args.out_dir, "PERF_BASELINE.md")
    with open(mp, "w", encoding="utf-8") as f:
        f.write(render(result))

    print(render(result))
    print("已写入：%s" % jp)
    print("已写入：%s" % mp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
