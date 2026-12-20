# -*- coding: utf-8 -*-
"""M7：最小端到端验收 E2E-1 / E2E-2（V2 §11.6）。

每次运行在 WSL 中启动一个隔离数据的后端（独立端口 + 独立 ENS_CLONE_DATA
临时目录），跑完后删除本次创建的容器和数据目录，不触碰日常后端数据。

E2E-1 核心链路：
  创建 AR（真实 eNSP Pro 镜像）与 S 交换机 → 建立链路 → 启动拓扑 →
  WebSocket 终端连接 AR → display version / ping 127.0.0.1 →
  WebSocket 连接 S 交换机 → VLAN 10 → 端口加入 VLAN 10 → Vlanif10 配 IP →
  display current-configuration → 校验配置模型/端口 up/up/HTTP 与 WS 状态一致。

E2E-2 错误路径：
  非法 VLAN ID（PARAM_INVALID）→ 不存在接口（SEMANTIC_NOT_FOUND）→
  低权限 operator 执行配置（PERMISSION_DENIED）；每次错误后配置文本必须逐字不变。

依赖：Python 3.14 自带 urllib + 已安装的 websockets.sync.client；Windows 侧调用
`wsl` 启动 /opt/ensp-clone 的隔离 uvicorn。用法：
    python tools/e2e_acceptance.py --runs 3 --out-dir docs/reports/e2e_results
    python tools/e2e_acceptance.py --out work/e2e_one.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import warnings
from datetime import datetime, timezone
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WSL_PROJECT = "/opt/ensp-clone"
PROMPT_RE = re.compile(r"(?:<[^>\r\n]+>|\[[^\]\r\n]+\])\s*$")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def normalize(text: str) -> str:
    text = ANSI_RE.sub("", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text


def http_json(base: str, method: str, path: str, body=None, timeout=15.0):
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        raise RuntimeError("HTTP %s %s -> %s: %s" % (method, path, e.code, raw))


class WSConsole:
    def __init__(self, url: str, timeout=10.0):
        from websockets.sync.client import connect
        warnings.filterwarnings("ignore", category=DeprecationWarning)
        self.ws = connect(url, open_timeout=timeout, close_timeout=2,
                          max_size=None)

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass

    def _recv(self, timeout):
        try:
            return self.ws.recv(timeout=timeout)
        except TimeoutError:
            return None

    def wait_prompt(self, timeout=45.0, minimum=0.05):
        end = time.time() + timeout
        buf = ""
        last = time.time()
        while time.time() < end:
            msg = self._recv(0.2)
            if msg is None:
                text = normalize(buf)
                if (time.time() - last >= minimum
                        and PROMPT_RE.search(text) and buf.endswith(("\r", " ", "\n"))):
                    break
                continue
            try:
                obj = json.loads(msg)
            except Exception:
                obj = {"t": "o", "d": str(msg)}
            if obj.get("t") != "o":
                continue
            chunk = obj.get("d", "")
            if "---- More ----" in chunk:
                self.ws.send(json.dumps({"t": "i", "d": " "}))
                chunk = chunk.replace("---- More ----", "")
            if chunk:
                buf += chunk
                last = time.time()
            text = normalize(buf)
            if (time.time() - last >= minimum
                    and PROMPT_RE.search(text)
                    and (chunk.endswith(("\r", " ", "\n", "<", ">")) or len(buf) > 0)):
                # prompt 在末尾且安静了至少 minimum 秒，视为命令完成
                break
        return normalize(buf)

    def command(self, cmd: str, timeout=10.0):
        self.ws.send(json.dumps({"t": "i", "d": cmd + "\r"}))
        out = self.wait_prompt(timeout=timeout)
        rc = 0 if "error:" not in out.lower() else 1
        return out, rc

    def set_role(self, role: str, timeout=5.0):
        self.ws.send(json.dumps({"t": "role", "role": role}))
        out = self.wait_prompt(timeout=timeout, minimum=0.05)
        return out


def _extract_config(display_output: str, config_text: str):
    """从 display current-configuration 输出提取配置块，与 HTTP 文本归一比较。"""
    def lines(text):
        out = []
        for ln in normalize(text).splitlines():
            s = ln.rstrip()
            if not s:
                continue
            out.append(s)
        return out
    want = lines(config_text)
    text = "\n".join(lines(display_output))
    # 找到以 # 开始，包含 sysname，直到 return 的块
    m = re.search(r"(?ms)(^#\s*$\n^sysname\b.*?^return\s*$)", text)
    if not m:
        # 某些输出可能首行 # 与 sysname 之间有空行/其他文本；放宽到 sysname 行前
        idx = text.find("sysname ")
        ridx = text.find("\nreturn", idx)
        if idx < 0 or ridx < 0:
            return False, "display 输出中找不到配置块", want
        block = text[idx:ridx + len("\nreturn")]
    else:
        block = m.group(1)
    got = [x for x in block.splitlines() if x.strip()]
    return got == want, block, want


def _cleanup_wsl(data_dir: str, port: int, dev_ids, log_path: str):
    names = " ".join("ensp_" + str(x)[:10] for x in dev_ids if x)
    cmd = (
        "pkill -f 'uvicorn app.main:app.*--port %d' 2>/dev/null || true; "
        "for n in %s; do docker rm -f $n >/dev/null 2>&1 || true; done; "
        "rm -rf %s %s"
    ) % (port, names or "ensp__none__", data_dir, log_path)
    try:
        subprocess.run(["wsl", "-e", "bash", "-lc", cmd],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    except Exception:
        pass


def _start_ws_backend(port: int, tag: str):
    data_dir = "/tmp/ensp_m7_e2e_%s" % tag
    log_path = "/tmp/ensp_m7_e2e_%s.log" % tag
    cmd = (
        "rm -rf {d} {l}; mkdir -p {d}; cd {proj}; "
        "ENS_CLONE_DATA={d} nohup setsid .venv/bin/uvicorn app.main:app "
        "--host 0.0.0.0 --port {port} >{l} 2>&1 </dev/null & "
        "pid=$!; disown; sleep 2; echo $pid > {d}/backend.pid"
    ).format(d=data_dir, l=log_path, proj=WSL_PROJECT, port=port)
    r = subprocess.run(["wsl", "-e", "bash", "-lc", cmd],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    if r.returncode != 0:
        raise RuntimeError("启动 WSL 隔离后端失败：%s" % (r.stderr or r.stdout)[-500:])
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            _st, h = http_json(base, "GET", "/api/health", timeout=2)
            if isinstance(h, dict) and "devices" in h:
                return base, data_dir, log_path
        except Exception:
            time.sleep(0.5)
    log = subprocess.run(["wsl", "-e", "bash", "-lc", "cat %s 2>/dev/null" % log_path],
                         capture_output=True, text=True, encoding="utf-8",
                         errors="replace").stdout
    raise RuntimeError("隔离后端未就绪：%s" % log[-500:])


def run_once(port: int, tag: str, keep: bool = False):
    """在干净隔离环境跑一次 E2E-1 + E2E-2，返回结构化结果。"""
    started = time.time()
    result = {
        "run_id": tag, "started_at": _now(), "port": port,
        "passed": False, "steps": [], "errors": [],
        "e2e1": {}, "e2e2": {},
    }
    dev_ids = []
    data_dir = log_path = ""
    base = ""
    try:
        base, data_dir, log_path = _start_ws_backend(port, tag)
        # 1. 创建拓扑：AR 真实镜像 + S 交换机
        _s, ar = http_json(base, "POST", "/api/devices",
                           {"type": "router", "icon": "ar", "x": 100, "y": 100})
        dev_ids.append(ar["id"])
        _s, sw = http_json(base, "POST", "/api/devices",
                           {"type": "switch", "icon": "s", "x": 300, "y": 100})
        dev_ids.append(sw["id"])
        _s, link = http_json(base, "POST", "/api/links",
                             {"a": ar["id"], "a_port": 0,
                              "b": sw["id"], "b_port": 0})
        result["e2e1"]["devices"] = {"ar": ar, "switch": sw, "link": link.get("id")}
        _s, started_all = http_json(base, "POST", "/api/start-all")
        if not started_all.get("ok"):
            raise RuntimeError("start-all 失败：%s" % started_all)
        # 等待全部 ready（真实 AR 首次启动约 30-60 秒）
        deadline = time.time() + 150
        health = {}
        while time.time() < deadline:
            _s, health = http_json(base, "GET", "/api/health")
            if health.get("ready") == health.get("total") and health.get("total") == 2:
                break
            time.sleep(2)
        else:
            raise RuntimeError("拓扑未就绪：%s" % health)
        # 2. 桌面终端（WebSocket）连接 AR（真实镜像）
        ar_ws = WSConsole("ws://127.0.0.1:%d/ws/console/%s" % (port, ar["id"]))
        ar_banner = ar_ws.wait_prompt(timeout=60, minimum=3.0)
        if "Huawei" not in ar_banner and "VRP" not in ar_banner and "eNSP" not in ar_banner:
            raise RuntimeError("AR 控制台横幅异常：%r" % ar_banner[-300:])
        ver_out, ver_rc = ar_ws.command("display version", timeout=10)
        ver_m = re.search(r"VRP \(R\) software, Version [^\n]+", ver_out)
        version_line = ver_m.group(0).strip() if ver_m else ""
        if ver_rc != 0 or not version_line:
            raise RuntimeError("AR display version 失败：%r" % ver_out[-500:])
        ping_out, ping_rc = ar_ws.command("ping 127.0.0.1", timeout=12)
        if ping_rc != 0 or "0.00% packet loss" not in ping_out \
                or "5 packet(s) received" not in ping_out:
            raise RuntimeError("AR ping 127.0.0.1 失败：%r" % ping_out[-800:])
        result["e2e1"]["ar_version"] = version_line
        result["e2e1"]["ar_ping"] = "5/5, 0.00% packet loss"
        ar_ws.close()
        result["steps"].append("E2E1-1 AR 真实镜像版本与 ping 通")
        # 3. WebSocket 连接 S 交换机，执行配置步骤
        sw_ws = WSConsole("ws://127.0.0.1:%d/ws/console/%s" % (port, sw["id"]))
        sw_banner = sw_ws.wait_prompt(timeout=10, minimum=0.5)
        if sw["name"] not in sw_banner and "Huawei" not in sw_banner:
            raise RuntimeError("交换机控制台横幅异常：%r" % sw_banner[-300:])
        cmds = [
            "system-view", "vlan 10", "quit",
            "interface GE1/0/1", "port link-type access",
            "port default vlan 10", "quit",
            "interface Vlanif10", "ip address 10.10.10.1 24", "quit",
        ]
        for c in cmds:
            out, rc = sw_ws.command(c, timeout=8)
            if rc != 0:
                raise RuntimeError("交换机命令 %r 返回错误：%r" % (c, out[-500:]))
        disp, disp_rc = sw_ws.command("display current-configuration", timeout=8)
        if disp_rc != 0:
            raise RuntimeError("display current-configuration 失败：%r" % disp[-500:])
        result["steps"].append("E2E1-2 S 交换机 VLAN10 / 端口 / Vlanif10 配置")
        # 4. 配置模型断言
        _s, cfg = http_json(base, "GET", "/api/devices/%s/config" % sw["id"])
        cfg_text = cfg.get("text", "")
        expected = [
            "vlan batch 10",
            "interface GE1/0/1",
            " port link-type access",
            " port default vlan 10",
            "interface Vlanif10",
            " ip address 10.10.10.1 255.255.255.0",
        ]
        for line in expected:
            if line not in cfg_text:
                raise RuntimeError("配置模型缺少 %r：\n%s" % (line, cfg_text))
        ok, block, want = _extract_config(disp, cfg_text)
        if not ok:
            raise RuntimeError("display 输出与配置模型不一致：\nDISPLAY:\n%s\nMODEL:\n%s"
                               % (block, cfg_text))
        result["e2e1"]["config_model"] = expected
        result["steps"].append("E2E1-3 配置状态与 display 输出一致")
        # 5. GUI/接口 up/up：桌面端读取 /api/state + /api/devices/{id}/ports
        _s, sw_ports = http_json(base, "GET", "/api/devices/%s/ports" % sw["id"])
        _s, ar_ports = http_json(base, "GET", "/api/devices/%s/ports" % ar["id"])
        p_sw = next((p for p in sw_ports.get("ports", []) if p.get("port") == 0), {})
        p_ar = next((p for p in ar_ports.get("ports", []) if p.get("port") == 0), {})
        if not (p_sw.get("up") is True and p_ar.get("up") is True):
            raise RuntimeError("接口未 up：switch=%s router=%s"
                               % (p_sw, p_ar))
        _s, state = http_json(base, "GET", "/api/state")
        stat = state.get("status") or {}
        if isinstance(stat, dict):
            vals = list(stat.values()) if all(not isinstance(v, dict) for v in stat.values()) else []
        elif isinstance(stat, list):
            vals = [x.get("status") if isinstance(x, dict) else x for x in stat]
        else:
            vals = []
        # statuses() 也可能是 {"devid":"running"} 字典；做兼容判断
        status_ok = True
        if isinstance(stat, dict):
            for did in (ar["id"], sw["id"]):
                v = stat.get(did)
                if isinstance(v, dict):
                    v = v.get("status")
                if v and v != "running":
                    status_ok = False
        if not status_ok:
            raise RuntimeError("/api/state 状态不是 running：%s" % stat)
        result["e2e1"]["ports"] = {"switch": p_sw, "router": p_ar}
        result["steps"].append("E2E1-4 GUI 共享接口状态 up/up")
        # 6. 第二 WebSocket 客户端看到同一状态
        sw_ws2 = WSConsole("ws://127.0.0.1:%d/ws/console/%s" % (port, sw["id"]))
        sw_ws2.wait_prompt(timeout=10, minimum=0.5)
        disp2, rc2 = sw_ws2.command("display current-configuration", timeout=8)
        if rc2 != 0:
            raise RuntimeError("第二 WS 客户端 display 失败")
        ok2, block2, _ = _extract_config(disp2, cfg_text)
        if not ok2 or " ".join(block2.split()) != " ".join(block.split()):
            raise RuntimeError("两个 WS 客户端配置不一致")
        sw_ws2.close()
        result["steps"].append("E2E1-5 两个 WS 客户端与 HTTP 配置一致")
        # 7. E2E-2 错误路径（当前在 system 视图，配置状态记录基线）
        err_results = {}
        before = http_json(base, "GET", "/api/devices/%s/config" % sw["id"])[1]["text"]
        cases = [
            ("illegal_vlan", "vlan 5000", "PARAM_INVALID"),
            ("missing_interface", "interface GE1/0/99", "SEMANTIC_NOT_FOUND"),
        ]
        for name, cmd, code in cases:
            out, rc = sw_ws.command(cmd, timeout=8)
            if code not in out:
                raise RuntimeError("E2E2 %s 未返回 %s：%r" % (name, code, out[-500:]))
            after = http_json(base, "GET", "/api/devices/%s/config" % sw["id"])[1]["text"]
            if after != before:
                raise RuntimeError("E2E2 %s 产生了状态副作用：\n%s\n→\n%s"
                                   % (name, before, after))
            err_results[name] = {"command": cmd, "code": code, "rc": rc,
                                 "output_tail": out[-260:]}
        # 低权限执行受限命令：operator 允许 system 视图但禁止 vlan 配置族
        auth_out = sw_ws.set_role("operator")
        if "role=operator" not in auth_out:
            raise RuntimeError("切换 operator 角色失败：%r" % auth_out[-300:])
        out_perm, rc_perm = sw_ws.command("vlan 20", timeout=8)
        if "PERMISSION_DENIED" not in out_perm:
            raise RuntimeError("E2E2 low_privilege 未返回 PERMISSION_DENIED：%r"
                               % out_perm[-500:])
        after = http_json(base, "GET", "/api/devices/%s/config" % sw["id"])[1]["text"]
        if after != before:
            raise RuntimeError("E2E2 low_privilege 产生了状态副作用")
        err_results["low_privilege"] = {
            "command": "vlan 20", "role": "operator", "code": "PERMISSION_DENIED",
            "rc": rc_perm, "output_tail": out_perm[-260:],
        }
        result["e2e2"] = err_results
        result["steps"].append("E2E2-1 非法 VLAN / 不存在接口 / 低权限拒绝且零副作用")
        sw_ws.close()
        result["passed"] = True
    except Exception as e:
        result["errors"].append("%s: %s" % (type(e).__name__, e))
    finally:
        if dev_ids:
            for did in list(dev_ids):
                try:
                    if base:
                        http_json(base, "DELETE", "/api/devices/%s" % did, timeout=5)
                except Exception:
                    pass
        if data_dir:
            _cleanup_wsl(data_dir, port, dev_ids, log_path)
        result["ended_at"] = _now()
        result["duration_s"] = round(time.time() - started, 1)
    return result


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="E2E-1 / E2E-2 验收")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--port-base", type=int, default=8041)
    ap.add_argument("--out", default="")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--tag", default="")
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir) if args.out_dir else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for i in range(args.runs):
        tag = args.tag or ("%s_%d" % (datetime.now().strftime("%Y%m%d_%H%M%S"), i + 1))
        tag = "%s_%d" % (tag, i + 1) if args.runs > 1 else tag
        port = args.port_base + i
        print("== E2E run %d/%d port=%d tag=%s ==" % (i + 1, args.runs, port, tag),
              flush=True)
        res = run_once(port, tag)
        results.append(res)
        print("   %s (%.1fs) %s" % ("PASS" if res["passed"] else "FAIL",
                                   res["duration_s"], "; ".join(res["errors"])),
              flush=True)
        if out_dir:
            (out_dir / ("run_%d.json" % (i + 1))).write_text(
                json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.out:
        Path(args.out).write_text(json.dumps(results[0] if len(results) == 1 else results,
                                             ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    consecutive = len(results) == args.runs and all(r["passed"] for r in results)
    summary = {
        "schema": 1,
        "generated_at": _now(),
        "runs": args.runs,
        "passed_runs": sum(1 for r in results if r["passed"]),
        "consecutive_passed": consecutive,
        "results": [{"run_id": r["run_id"], "passed": r["passed"],
                     "duration_s": r["duration_s"], "started_at": r["started_at"],
                     "ended_at": r["ended_at"], "errors": r["errors"]}
                    for r in results],
    }
    if out_dir:
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("E2E 总结：%d/%d 通过；连续通过=%s"
          % (summary["passed_runs"], summary["runs"],
             summary["consecutive_passed"]))
    return 0 if consecutive else 1


if __name__ == "__main__":
    sys.exit(main())
