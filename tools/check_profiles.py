# -*- coding: utf-8 -*-
"""M6 Profile 治理门禁（V2 §5 / §11.2 / §11.5）。

检查：
  1. profiles.json 字段合法、角色/能力/版本/override 声明完整；
  2. models.json 中每个设备族/设备类型都能解析到唯一 Profile；
  3. 接口命名由 Profile 单一来源驱动，与 catalog/CATALOG 运行时一致；
  4. 未登记版本写 UNKNOWN，登记/部分登记有证据，兼容级别按 §5.5 封顶；
  5. 命令族冲突都有显式 override（原因/来源/测试 ID）；
  6. 当前 Profile 能力裁剪不改变已批准帮助基线（有变化必须重新走基线批准）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CLONE = os.path.join(ROOT, "clone")
TREE = os.path.join(CLONE, "vrp_cmdtree")
for p in (HERE, CLONE, TREE):
    if p not in sys.path:
        sys.path.insert(0, p)

from app import catalog, profiles                         # noqa: E402
from vrp_cmdtree.family_conflicts import find_conflicts   # noqa: E402

SPECS = os.path.join(TREE, "specs")
MODELS = os.path.join(SPECS, "models.json")


def check() -> tuple[list[str], dict]:
    errors: list[str] = []
    reg = profiles.registry()
    errors.extend(reg.errors)

    # 1) 型号 / 设备类型覆盖
    try:
        with open(MODELS, encoding="utf-8") as f:
            models = json.load(f)
    except Exception as e:
        models = {}
        errors.append("无法读取 models.json：%s" % e)
    families = set()
    for fam in (models.get("exact") or {}).values():
        families.add(fam)
    for fam in (models.get("_palette") or {}).values():
        families.add(fam)
    for rule in models.get("prefix") or []:
        if rule.get("family"):
            families.add(rule["family"])
    for fam in sorted(families):
        hits = [p for p in reg.all() if p.family == fam]
        if not hits:
            errors.append("models.json 的设备族 %s 没有对应 Profile" % fam)
    for dtype in sorted(catalog.CATALOG):
        if reg.for_device_type(dtype) is None:
            errors.append("CATALOG 设备类型 %s 没有对应 Profile" % dtype)
    for p in reg.all():
        if p.runtime_adapter not in profiles.RUNTIME_ADAPTERS:
            errors.append("%s runtime_adapter 非法" % p.profile_id)
        if p.config_commit_mode != "immediate":
            errors.append("%s 首期 config_commit_mode 必须为 immediate" % p.profile_id)
        if p.rbac_supported is not False:
            errors.append("%s rbac_supported 必须标注 false" % p.profile_id)
        ref = reg.reference_version(p)
        if ref.get("version") == "UNKNOWN" and not ref.get("evidence"):
            errors.append("%s UNKNOWN 版本缺证据说明" % p.profile_id)
        if p.runtime_adapter in ("host_simulator", "real_image"):
            cap = reg.compatibility_cap(p)
            if ref.get("status") != "registered" and cap != "C1":
                errors.append("%s 未登记版本兼容级别不得高于 C1（当前 %s）" % (
                    p.profile_id, cap))

    # 2) 接口命名单一来源：Profile → catalog
    naming_checked = 0
    for dtype, cfg in catalog.CATALOG.items():
        prof = reg.for_device_type(dtype)
        if prof is None or not prof.interface_naming:
            continue
        n = prof.interface_naming
        if cfg.get("ports") != n.get("count"):
            errors.append("%s 端口数量不一致：catalog=%s profile=%s" % (
                dtype, cfg.get("ports"), n.get("count")))
        if cfg.get("if_prefix") != n.get("prefix"):
            errors.append("%s 接口前缀不一致：catalog=%s profile=%s" % (
                dtype, cfg.get("if_prefix"), n.get("prefix")))
        if int(cfg.get("first_index", 0)) != int(n.get("first_index", 0)):
            errors.append("%s 接口起始序号不一致" % dtype)
        rx = reg.interface_regex(prof)
        for i in range(int(n.get("count", 0))):
            name = reg.interface_name(prof, i)
            if not rx.match(name):
                errors.append("%s 接口命名不符合 pattern：%s" % (prof.profile_id, name))
            if catalog.if_name(dtype, i) != name:
                errors.append("%s 接口命名与 catalog 不一致：%s != %s" % (
                    dtype, catalog.if_name(dtype, i), name))
            naming_checked += 1

    # 3) 命令族冲突与 override 声明
    overrides: dict[str, list[dict]] = {}
    for p in reg.all():
        if p.runtime_adapter == "non_vrp_adapter":
            continue
        overrides.setdefault(p.family, []).extend(p.overrides)
    fams = [fam for fam in sorted(families) if fam not in ("terminal", "cloud")]
    report, conflict_errors = find_conflicts(SPECS, fams, overrides)
    errors.extend(conflict_errors)
    for item in report:
        ov = item.get("override") or {}
        if not all(str(ov.get(k, "")).strip() for k in ("reason", "source", "test_id")):
            errors.append("冲突 %s/%s 缺有效 override 字段" % (
                item["family"], item["syntax"]))

    # 4) 能力裁剪不得悄悄改变已批准帮助基线：当前真实 Profile 的裁剪集合必须为空
    from vrp_cmdtree.loader import TreeStore
    from vrp_cmdtree.model import CommandTree
    store = TreeStore(os.path.join(TREE, "cmdtree"))
    trims = {}
    for model in ("S5700", "CE6800", "AC6605", "AirEngine 9700",
                  "USG6000F-E", "AR6700", "NE40E"):
        prof = reg.for_model(model)
        raw = store.load_for_model(model)
        if prof is None or raw is None:
            continue
        tree = CommandTree.from_dict(raw.to_dict())
        removed = reg.apply_capabilities(tree, prof)
        trims[prof.profile_id] = removed
        if removed:
            errors.append("Profile %s 当前裁剪会改变已批准帮助基线：%s" % (
                prof.profile_id, ", ".join(removed[:5])))

    stats = {
        "profiles": len(reg.all()),
        "naming_checked": naming_checked,
        "conflicts": len(report),
        "overrides": sum(1 for x in report if x.get("override")),
        "trims": trims,
        "unknown_versions": sum(1 for p in reg.all()
                                if reg.reference_version(p).get("version") == "UNKNOWN"),
        "partial_versions": sum(1 for p in reg.all()
                                if reg.reference_version(p).get("status") == "partial"),
    }
    return errors, stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    errors, stats = check()
    if args.json:
        print(json.dumps({"errors": errors, "stats": stats}, ensure_ascii=False, indent=2))
    else:
        print("Profile %d 个；接口命名核对 %d 项；命令族冲突 %d 处（显式 override %d）" % (
            stats["profiles"], stats["naming_checked"], stats["conflicts"],
            stats["overrides"]))
        print("版本登记：UNKNOWN %d 个 Profile，部分登记 %d 个 Profile" % (
            stats["unknown_versions"], stats["partial_versions"]))
        if errors:
            print("\n阻断项 %d 条：" % len(errors))
            for e in errors:
                print("  - " + e)
            return 1
        print("Profile 治理门禁通过")
    return 1 if errors else 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
