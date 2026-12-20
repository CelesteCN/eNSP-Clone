#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitHub 发布元数据结构检查（仅标准库）：Issue Forms、工作流、Dependabot 与 PR 模板。"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWED_TYPES = {"markdown", "input", "textarea", "dropdown", "checkboxes"}
ALLOWED_LABELS = {"compatibility", "bug", "enhancement"}
ISSUE_FORMS = ("device-compatibility.yml", "cli-bug.yml", "feature-request.yml")


def _read(path: Path, errors, label):
    if not path.is_file():
        errors.append("缺少文件: %s" % label)
        return ""
    text = path.read_text(encoding="utf-8")
    if "\t" in text:
        errors.append("%s 包含制表符（应使用空格缩进）" % label)
    return text


def check_issue_form(path: Path, rel: str, errors):
    text = _read(path, errors, rel)
    if not text:
        return 0
    top = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z_]+):\s*(.*)$", line)
        if m:
            top[m.group(1)] = m.group(2).strip()
    for key in ("name", "description", "title", "labels", "body"):
        if key not in top:
            errors.append("%s 缺少顶层字段: %s" % (rel, key))
    for key in ("name", "description", "title"):
        if not top.get(key):
            errors.append("%s 字段不能为空: %s" % (rel, key))
    labels = re.findall(r"[\"']([^\"']+)[\"']", top.get("labels", ""))
    if not labels:
        errors.append("%s labels 应是非空列表" % rel)
    for label in labels:
        if label not in ALLOWED_LABELS:
            errors.append("%s 使用了未登记标签: %s" % (rel, label))

    lines = text.splitlines()
    try:
        body_start = next(i for i, line in enumerate(lines) if re.match(r"^body:\s*$", line))
    except StopIteration:
        errors.append("%s 缺少 body 块" % rel)
        return 0
    starts = [i for i in range(body_start + 1, len(lines))
              if re.match(r"^  - type:\s*\S+", lines[i])]
    if not starts:
        errors.append("%s body 没有任何表单项" % rel)
        return 0
    seen_ids = set()
    required_count = 0
    for idx, start in enumerate(starts):
        end = starts[idx + 1] if idx + 1 < len(starts) else len(lines)
        block = lines[start:end]
        m = re.match(r"^  - type:\s*(\S+)\s*$", block[0])
        item_type = m.group(1) if m else ""
        if item_type not in ALLOWED_TYPES:
            errors.append("%s 表单项类型非法: %s" % (rel, item_type))
            continue
        block_text = "\n".join(block)
        item_id = ""
        id_match = re.search(r"^    id:\s*([a-z0-9_]+)\s*$", block_text, re.M)
        if id_match:
            item_id = id_match.group(1)
        if item_type == "markdown":
            if item_id:
                errors.append("%s markdown 项不应设置 id" % rel)
            if not re.search(r"^      value:\s*\S", block_text, re.M) and "value: |" not in block_text:
                errors.append("%s markdown 项缺少 value" % rel)
            if "value: |" in block_text:
                val_idx = next(i for i, l in enumerate(block) if "value: |" in l)
                content = [l.strip() for l in block[val_idx + 1:] if l.strip()]
                if not content:
                    errors.append("%s markdown 内容为空" % rel)
            continue
        if not item_id:
            errors.append("%s %s 项缺少合法 id" % (rel, item_type))
        elif item_id in seen_ids:
            errors.append("%s 表单 id 重复: %s" % (rel, item_id))
        else:
            seen_ids.add(item_id)
        if "    attributes:" not in block_text:
            errors.append("%s %s 项缺少 attributes" % (rel, item_id or item_type))
        if "      label:" not in block_text:
            errors.append("%s %s 项缺少 attributes.label" % (rel, item_id or item_type))
        if item_type == "dropdown":
            opt_lines = [l for l in block if re.match(r"^        - .+", l)]
            if len(opt_lines) < 2:
                errors.append("%s %s dropdown 至少需要两个选项" % (rel, item_id))
        if item_type == "checkboxes":
            opt_starts = [i for i, l in enumerate(block) if re.match(r"^        - label:\s*.+", l)]
            if not opt_starts:
                errors.append("%s %s checkboxes 缺少选项" % (rel, item_id))
            for oi in opt_starts:
                opt_block = "\n".join(block[oi:oi + 3])
                if "unchecked" in opt_block:
                    pass
        if re.search(r"^    validations:\s*$", block_text, re.M):
            if re.search(r"^      required:\s*true\s*$", block_text, re.M):
                required_count += 1
        elif "validations:" in block_text:
            errors.append("%s %s validations 缩进异常" % (rel, item_id or item_type))
    if required_count == 0:
        errors.append("%s 至少需要一项 required: true" % rel)
    return len(starts)


def check_issue_config(path: Path, rel: str, errors):
    text = _read(path, errors, rel)
    if text and not re.search(r"^blank_issues_enabled:\s*false\s*$", text, re.M):
        errors.append("%s 应设置 blank_issues_enabled: false" % rel)


def check_workflow(path: Path, rel: str, errors):
    text = _read(path, errors, rel)
    if not text:
        return 0
    for marker in ("name:", "on:", "permissions:", "jobs:", "contents: read",
                   "pull_request", "branches: [main]", "concurrency:"):
        if marker not in text:
            errors.append("%s 缺少必要配置: %s" % (rel, marker))
    if "pull_request_target" in text:
        errors.append("%s 不应使用 pull_request_target" % rel)
    if re.search(r"permissions:\s*write-all", text):
        errors.append("%s 不应授予 write-all 权限" % rel)
    jobs = re.findall(r"^  ([a-z0-9_-]+):\s*$", text, re.M)
    expected_jobs = {"linux-checks", "windows-desktop"}
    for job in sorted(expected_jobs - set(jobs)):
        errors.append("%s 缺少 job: %s" % (rel, job))
    for job in sorted(expected_jobs & set(jobs)):
        start = text.index("\n  %s:" % job)
        rest = text[start + 1:]
        next_jobs = [rest.find("\n  %s:" % other) for other in jobs if other != job and rest.find("\n  %s:" % other) > 0]
        block = rest[:min(next_jobs)] if next_jobs else rest
        for marker in ("runs-on:", "steps:", "- uses:", "run:"):
            if marker not in block:
                errors.append("%s %s 缺少: %s" % (rel, job, marker))
    for marker in ('python-version: "3.14"', "clone/requirements.lock.txt",
                   "desktop/requirements.txt", "tools/security_scan.py",
                   "tools/run_tests.py --no-desktop", "tools/run_tests.py --ui",
                   "desktop\\build.bat"):
        if marker not in text:
            errors.append("%s 缺少 CI 步骤配置: %s" % (rel, marker))
    if text.count('python-version: "3.14"') < 2:
        errors.append("%s 两个 job 都应固定 Python 3.14" % rel)
    return len(expected_jobs & set(jobs))


def check_dependabot(path: Path, rel: str, errors):
    text = _read(path, errors, rel)
    if not text:
        return 0
    if not re.search(r"^version:\s*2\s*$", text, re.M):
        errors.append("%s 缺少 version: 2" % rel)
    blocks = re.split(r"(?m)^  - package-ecosystem:\s*", text)[1:]
    if len(blocks) != 3:
        errors.append("%s 应包含 3 个更新项（当前 %d）" % (rel, len(blocks)))
    expected = {("pip", "/clone"), ("pip", "/desktop"), ("github-actions", "/")}
    seen = set()
    for block in blocks:
        lines = block.splitlines()
        eco = lines[0].strip()
        dm = re.search(r"^\s+directory:\s*\"([^\"]+)\"", block, re.M)
        directory = dm.group(1) if dm else ""
        if re.search(r"^    schedule:\s*$", block, re.M) and "interval: weekly" not in block:
            errors.append("%s %s 应使用 weekly 计划" % (rel, eco))
        if "open-pull-requests-limit:" not in block:
            errors.append("%s %s 缺少 open-pull-requests-limit" % (rel, eco))
        seen.add((eco, directory))
    for pair in sorted(expected - seen):
        errors.append("%s 缺少更新配置: %s %s" % (rel, pair[0], pair[1]))
    return len(blocks)


def check_pr_template(path: Path, rel: str, errors):
    text = _read(path, errors, rel)
    if not text:
        return
    for marker in ("## 变更说明", "## 验证", "## 合规确认", "tools/run_tests.py",
                   "tools/security_scan.py", "未把 synthetic 样本或阶段性豁免写成真实设备验证通过"):
        if marker not in text:
            errors.append("%s 缺少必要内容: %s" % (rel, marker))
    if text.count("- [ ]") < 5:
        errors.append("%s 检查项过少" % rel)


def check_security_doc(root: Path, errors):
    path = root / "SECURITY.md"
    if not path.is_file():
        errors.append("缺少文件: SECURITY.md")
        return
    text = path.read_text(encoding="utf-8")
    for marker in ("Security Advisories", "私密", "main"):
        if marker not in text:
            errors.append("SECURITY.md 缺少说明: %s" % marker)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="检查 GitHub Issue Forms/工作流/Dependabot/PR 模板")
    ap.add_argument("--root", default=str(ROOT))
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    errors = []
    forms = 0
    form_dir = root / ".github" / "ISSUE_TEMPLATE"
    for name in ISSUE_FORMS:
        rel = ".github/ISSUE_TEMPLATE/" + name
        forms += check_issue_form(form_dir / name, rel, errors)
    check_issue_config(form_dir / "config.yml", ".github/ISSUE_TEMPLATE/config.yml", errors)
    jobs = check_workflow(root / ".github" / "workflows" / "ci.yml", ".github/workflows/ci.yml", errors)
    updates = check_dependabot(root / ".github" / "dependabot.yml", ".github/dependabot.yml", errors)
    check_pr_template(root / ".github" / "PULL_REQUEST_TEMPLATE.md", ".github/PULL_REQUEST_TEMPLATE.md", errors)
    check_security_doc(root, errors)
    if errors:
        print("github metadata check FAILED (%d)" % len(errors))
        for err in errors:
            print("  - " + err)
        return 1
    print("github metadata ok (issue_forms=%d fields=%d jobs=%d dependabot_updates=%d)"
          % (len(ISSUE_FORMS), forms, jobs, updates))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
