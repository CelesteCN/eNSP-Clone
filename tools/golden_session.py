# -*- coding: utf-8 -*-
"""M7：Golden Session 入库校验与覆盖统计（V2 §9）。

来源分级：real-image / real-device / official-doc / synthetic。
硬规则：
  * 元数据字段齐全；唯一 session_id；command_id 必须落在命令台账；
  * official-doc / synthetic 必须有 reviewed_by；
  * real-image / real-device / official-doc 不得把版本写成 UNKNOWN；
  * synthetic 仅用于负例与边界，不得冒充正例/缩写/帮助；
  * 每个核心 Profile 至少一正例、一负例、一缩写、一帮助，且 synthetic
    样本占比不超过一半才算覆盖完成（§9.5 / §9.6）。

用法：
    python tools/golden_session.py [--dir docs/golden_sessions] [--gate] [--json]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SESSIONS_DIR = os.path.join(ROOT, "docs", "golden_sessions")
LEDGER = os.path.join(ROOT, "docs", "command_ledger.csv")
PROFILES = os.path.join(ROOT, "clone", "app", "profiles.json")

PROVENANCES = ("real-image", "real-device", "official-doc", "synthetic")
KINDS = ("positive", "negative", "abbr", "help", "boundary")
ERROR_CODES = ("PARAM_INVALID", "SEMANTIC_NOT_FOUND", "PERMISSION_DENIED",
               "FEATURE_UNSUPPORTED", "NOT_IMPLEMENTED")
REQUIRED_META = (
    "session_id", "device", "model", "version", "profile_id", "family",
    "provenance", "collected_at", "operator", "source_ref",
    "command_ids", "reviewed_by",
)
CORE_FAMILIES = ("s", "ce", "ac", "ap", "usg", "ar", "ne")


def load_ledger(path=LEDGER):
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return rows, {r["command_id"]: r for r in rows}


def validate_session(data, ledger_ids):
    """校验单个会话对象，返回 (errors, warnings)。"""
    errors, warnings = [], []
    if not isinstance(data, dict):
        return ["会话顶层必须是对象"], warnings
    for key in REQUIRED_META:
        if key not in data:
            errors.append("缺元数据字段 %s" % key)
    sid = str(data.get("session_id") or "").strip()
    if not sid:
        errors.append("session_id 为空")
    prov = str(data.get("provenance") or "")
    if prov not in PROVENANCES:
        errors.append("%s: provenance 非法：%r" % (sid, prov))
    for key in ("device", "model", "version", "profile_id", "family",
                "collected_at", "operator", "source_ref"):
        if key in data and not str(data.get(key) or "").strip():
            errors.append("%s: 元数据 %s 为空" % (sid, key))
    version = str(data.get("version") or "").strip()
    device = str(data.get("device") or "").strip()
    model = str(data.get("model") or "").strip()
    if prov in ("real-image", "real-device", "official-doc"):
        if version in ("", "UNKNOWN"):
            errors.append("%s: %s 会话禁止未注明版本号" % (sid, prov))
        if device.upper() == "UNKNOWN" or model.upper() == "UNKNOWN":
            errors.append("%s: %s 会话缺明确 device/model" % (sid, prov))
    if prov in ("official-doc", "synthetic"):
        if not str(data.get("reviewed_by") or "").strip():
            errors.append("%s: %s 会话必须填写 reviewed_by" % (sid, prov))
    cids = data.get("command_ids")
    if not isinstance(cids, list) or not cids:
        errors.append("%s: command_ids 必须是非空列表" % sid)
        cids = []
    for cid in cids:
        if cid not in ledger_ids:
            errors.append("%s: command_id 不存在于台账：%s" % (sid, cid))
    samples = data.get("samples")
    if not isinstance(samples, list) or not samples:
        errors.append("%s: samples 必须是非空列表" % sid)
        samples = []
    for i, sp in enumerate(samples):
        if not isinstance(sp, dict):
            errors.append("%s: samples[%d] 必须是对象" % (sid, i))
            continue
        kind = str(sp.get("kind") or "")
        if kind not in KINDS:
            errors.append("%s: samples[%d] kind 非法：%r" % (sid, i, kind))
        if kind == "boundary":
            warnings.append("%s: samples[%d] 为 boundary（不单独计入最小四类）"
                            % (sid, i))
        cmd = str(sp.get("command") or "").strip()
        if not cmd:
            errors.append("%s: samples[%d] 缺 command" % (sid, i))
        if "output" not in sp or not isinstance(sp.get("output"), str):
            errors.append("%s: samples[%d] 缺 output 字符串" % (sid, i))
        rc = sp.get("return_code", 0)
        if not isinstance(rc, int):
            errors.append("%s: samples[%d] return_code 必须为整数" % (sid, i))
        ec = sp.get("error_code", "")
        if ec and ec not in ERROR_CODES:
            errors.append("%s: samples[%d] error_code 非法：%r" % (sid, i, ec))
        if kind == "negative" and not ec:
            errors.append("%s: samples[%d] 负例必须标注 error_code" % (sid, i))
        if ec and prov == "synthetic" and ec not in str(sp.get("output") or ""):
            errors.append("%s: samples[%d] synthetic 负例输出未包含错误码 %s"
                          % (sid, i, ec))
        if kind == "abbr":
            canon = str(sp.get("canonical_command") or "").strip()
            if not canon:
                errors.append("%s: samples[%d] 缩写样本缺 canonical_command"
                              % (sid, i))
            elif canon.lower() == cmd.lower():
                errors.append("%s: samples[%d] 缩写命令与规范命令相同" % (sid, i))
        if prov == "synthetic" and kind not in ("negative", "boundary"):
            errors.append("%s: samples[%d] synthetic 仅用于负例与边界，不得标 %s"
                          % (sid, i, kind))
        sample_cid = sp.get("command_id", "")
        if sample_cid:
            if sample_cid not in ledger_ids:
                errors.append("%s: samples[%d] command_id 不在台账：%s"
                              % (sid, i, sample_cid))
            elif cids and sample_cid not in cids:
                errors.append("%s: samples[%d] command_id 未列入 command_ids：%s"
                              % (sid, i, sample_cid))
    return errors, warnings


def load_sessions(directory=SESSIONS_DIR):
    sessions = []
    errors, warnings = [], []
    ledger_rows, ledger_ids = load_ledger()
    if not os.path.isdir(directory):
        return [], ["缺 Golden Session 目录：%s" % directory], [], ledger_rows
    seen = {}
    for path in sorted(Path(directory).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            errors.append("%s: JSON 无法解析：%s" % (path.name, e))
            continue
        errs, warns = validate_session(data, ledger_ids)
        for e in errs:
            errors.append("%s: %s" % (path.name, e))
        for w in warns:
            warnings.append("%s: %s" % (path.name, w))
        sid = str(data.get("session_id") or "")
        if sid:
            if sid in seen:
                errors.append("%s: session_id 重复：%s（另见 %s）"
                              % (path.name, sid, seen[sid]))
            else:
                seen[sid] = path.name
        if isinstance(data, dict):
            data = dict(data)
            data["_file"] = path.name
            sessions.append(data)
    return sessions, errors, warnings, ledger_rows


def coverage(sessions, profiles_path=PROFILES):
    try:
        raw = json.loads(Path(profiles_path).read_text(encoding="utf-8"))
        profs = raw.get("profiles") or []
    except Exception:
        profs = []
    by_pid = {p.get("profile_id"): p for p in profs}
    result = []
    for fam in CORE_FAMILIES:
        prof = next((p for p in profs
                     if p.get("family") == fam and p.get("profile_id") in by_pid),
                    None)
        if prof is None:
            result.append({"family": fam, "profile_id": "", "complete": False,
                           "error": "Profile 未登记"})
            continue
        pid = prof.get("profile_id")
        mine = [s for s in sessions if s.get("profile_id") == pid]
        samples = [sp for s in mine for sp in (s.get("samples") or [])
                   if isinstance(sp, dict)]
        kinds = {sp.get("kind") for sp in samples}
        provs = [sp.get("provenance", "") for sp in samples]
        # 样本 provenance 以会话头为准（样本本身可省略 provenance）
        prov_count = {p: 0 for p in PROVENANCES}
        for s in mine:
            for sp in (s.get("samples") or []):
                if isinstance(sp, dict):
                    p = sp.get("provenance") or s.get("provenance") or ""
                    if p in prov_count:
                        prov_count[p] += 1
        total = sum(prov_count.values())
        synth_ratio = (prov_count["synthetic"] / total) if total else 0.0
        missing = [k for k in ("positive", "negative", "abbr", "help")
                   if k not in kinds]
        neg_codes = {sp.get("error_code") for sp in samples
                     if sp.get("kind") == "negative" and sp.get("error_code")}
        if not neg_codes:
            missing.append("negative_error_code")
        non_synth = total - prov_count["synthetic"]
        if total == 0:
            missing.append("session")
        if total and non_synth == 0:
            missing.append("non_synthetic_evidence")
        if synth_ratio > 0.5:
            missing.append("synthetic_over_half")
        result.append({
            "family": fam, "profile_id": pid,
            "sessions": len(mine), "samples": total,
            "kinds": sorted(k for k in kinds if k),
            "missing": sorted(set(missing)),
            "provenance": prov_count,
            "synthetic_ratio": round(synth_ratio, 3),
            "complete": not missing,
        })
    return result


def report(directory=SESSIONS_DIR):
    sessions, errors, warnings, _ = load_sessions(directory)
    cov = coverage(sessions)
    complete = sum(1 for c in cov if c.get("complete"))
    return {
        "sessions": len(sessions),
        "errors": errors,
        "warnings": warnings,
        "coverage": cov,
        "complete_profiles": complete,
        "core_profiles": len(CORE_FAMILIES),
    }


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Golden Session 校验与覆盖")
    ap.add_argument("--dir", default=SESSIONS_DIR)
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    rep = report(args.dir)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print("Golden Session %d 个；元数据/格式错误 %d 条；警告 %d 条"
              % (rep["sessions"], len(rep["errors"]), len(rep["warnings"])))
        for c in rep["coverage"]:
            print("  %-3s %-14s sessions=%-2d samples=%-3d synth=%.0f%% missing=%s %s"
                  % (c.get("family", "?"), c.get("profile_id", "-"),
                     c.get("sessions", 0), c.get("samples", 0),
                     100.0 * c.get("synthetic_ratio", 0.0),
                     ",".join(c.get("missing", [])) or "-",
                     "PASS" if c.get("complete") else "INCOMPLETE"))
        print("Golden 覆盖：%d/%d Profile 完成"
              % (rep["complete_profiles"], rep["core_profiles"]))
        for e in rep["errors"][:20]:
            print("  ERROR " + e)
    bad = bool(rep["errors"])
    if args.gate:
        bad = bad or rep["complete_profiles"] != rep["core_profiles"]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
