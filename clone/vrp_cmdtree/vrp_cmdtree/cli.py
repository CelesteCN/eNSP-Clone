# -*- coding: utf-8 -*-
"""命令行入口：采集 / 查看 / 交互试跑 / spec 转树 / 一键 demo。"""

import argparse
import os
import sys

from .console import Console
from .device import VrpDevice
from .harvest import Harvester, HarvestConfig
from .model import CommandTree
from .spec import parse_spec


def _dump(node, indent: str) -> None:
    for _, child in sorted(node.children.items()):
        print("%s%-24s %s" % (indent, child.name, child.help))
        for s in child.slots:
            print("%s  <%s> %s" % (indent, s.spec, s.help))
        _dump(child, indent + "    ")


def cmd_harvest(args) -> int:
    with Console(args.host, args.port, timeout=args.timeout) as c:
        h = Harvester(
            c,
            HarvestConfig(max_nodes=args.max_nodes),
            model=args.model,
            version=args.version,
            sysname=args.sysname or "",
        )
        tree = h.harvest()
    out_path = args.out or (args.model.replace("/", "_") + ".json.gz")
    tree.save(out_path)
    print("型号 %s：采集到 %d 个视图 / %d 个命令节点" % (tree.model, len(tree.views), tree.size()))
    for k in tree.view_keys():
        v = tree.view(k)
        print("  %-32s %4d 节点   进入方式: %s" % (k, v.size(), " -> ".join(v.path) or "(起始视图)"))
    print("已保存: %s" % out_path)
    return 0


def cmd_show(args) -> int:
    tree = CommandTree.load(args.tree)
    for key in tree.view_keys():
        if args.view and args.view not in key:
            continue
        v = tree.view(key)
        print("=== 视图 %s （%d 节点） ===" % (key, v.size()))
        for _, node in sorted(v.nodes.items()):
            print("  %-24s %s" % (node.name, node.help))
            for s in node.slots:
                print("      <%s> %s" % (s.spec, s.help))
            _dump(node, "      ")
    return 0


def cmd_run(args) -> int:
    tree = CommandTree.load(args.tree)
    dev = VrpDevice(tree, prompt=args.prompt, sysname=args.sysname)
    print("命令树已加载：%s（%d 个视图 / %d 个节点）" % (tree.model, len(tree.views), tree.size()))
    print("直接敲 ? 看当前视图能打的命令；quit 退出。")
    while True:
        try:
            line = input(dev.prompt + " ")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if line.strip().lower() in ("quit", "exit"):
            return 0
        text = dev.handle(line)
        if text:
            print(text)


def cmd_spec(args) -> int:
    with open(args.source, "r", encoding="utf-8") as f:
        tree = parse_spec(f.read(), model=args.model)
    tree.save(args.out)
    print("spec 转换完成：%d 个视图 / %d 个节点 -> %s" % (len(tree.views), tree.size(), args.out))
    return 0


def cmd_demo(args) -> int:
    """不用真机：起一个 mock 设备，采集一遍，再交互试跑。"""
    from .mock_vrp import serve

    srv, port = serve()
    try:
        with Console("127.0.0.1", port, timeout=5.0) as c:
            tree = Harvester(c, HarvestConfig(), model="MOCK").harvest()
    finally:
        srv.shutdown()
    out_path = args.out or "mock.json.gz"
    tree.save(out_path)
    print("mock 采集完成：%d 个视图 / %d 个节点 -> %s" % (len(tree.views), tree.size(), out_path))
    dev = VrpDevice(tree, prompt="<Mock>", sysname="Mock")
    for probe in ("display ap ?", "system-view", "vlan ?", "vlan 10"):
        print()
        print(dev.prompt + " " + probe)
        text = dev.handle(probe)
        if text:
            print(text)
        if probe == "system-view":
            dev.handle(probe)
            print(dev.prompt + " (已进入系统视图)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="vrp_cmdtree", description="VRP 命令树工具")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("harvest", help="从设备采集命令树")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=2000)
    p.add_argument("--model", default="UNKNOWN")
    p.add_argument("--version", default="")
    p.add_argument("--sysname", default="")
    p.add_argument("--max-nodes", type=int, default=8000)
    p.add_argument("--timeout", type=float, default=8.0)
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_harvest)

    p = sub.add_parser("show", help="打印命令树")
    p.add_argument("tree")
    p.add_argument("--view", default="")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("run", help="用命令树开一个交互式控制台")
    p.add_argument("tree")
    p.add_argument("--sysname", default="R1")
    p.add_argument("--prompt", default="<R1>")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("spec", help="把 DSL 文本转成命令树")
    p.add_argument("source")
    p.add_argument("--model", default="SPEC")
    p.add_argument("--out", default="spec.json.gz")
    p.set_defaults(func=cmd_spec)

    p = sub.add_parser("demo", help="用内置 mock 设备跑通全流程")
    p.add_argument("--out", default="mock.json.gz")
    p.set_defaults(func=cmd_demo)

    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
