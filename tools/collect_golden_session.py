# -*- coding: utf-8 -*-
"""从已运行的 WebSocket 控制台采集 Golden Session 会话（M7）。

在能 import ``websocket`` 的环境（桌面端 .venv）里运行，连接真实镜像或模拟设备
的 /ws/console/<dev_id>，按输入 JSON 脚本逐条发送命令并录制原始交互输出。
元数据由输入提供，工具不修改来源字段；采集后由 tools/golden_session.py 校验入库。

输入 JSON：
  {
    "metadata": {session 元数据字段...},
    "samples": [
      {"kind":"positive","command":"display version","pre_commands":[],
       "canonical_command":"display version","command_id":"c-...",
       "save_as":"display_version"}   # 可选，输出对象字段
    ]
  }

用法：
    python tools/collect_golden_session.py --ws ws://127.0.0.1:8021/ws/console/ID \
        --spec capture_spec.json --out docs/golden_sessions/xxx.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

PROMPT_RE = re.compile(r"(?:^|\n)(?:<[^>\r\n]+>|\[[^\]\r\n]+\])\s*$")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def normalize(text: str) -> str:
    text = ANSI_RE.sub("", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text


class Console:
    def __init__(self, ws):
        self.ws = ws

    def send(self, data: str):
        self.ws.send(json.dumps({"t": "i", "d": data}))

    def wait_prompt(self, timeout=30.0, minimum=0.2):
        end = time.time() + timeout
        buf = ""
        start = time.time()
        while time.time() < end:
            try:
                self.ws.settimeout(0.25)
                msg = self.ws.recv()
            except Exception:
                if time.time() - start >= minimum and buf and PROMPT_RE.search(buf):
                    break
                continue
            try:
                obj = json.loads(msg)
            except Exception:
                obj = {"t": "o", "d": str(msg)}
            if obj.get("t") != "o":
                continue
            chunk = obj.get("d", "")
            buf += chunk
            if "---- More ----" in chunk:
                self.ws.send(json.dumps({"t": "i", "d": " "}))
                buf = buf.replace("---- More ----", "")
                end = time.time() + 5.0
                continue
            if time.time() - start >= minimum and PROMPT_RE.search(buf):
                break
        return normalize(buf)

    def command(self, cmd: str, timeout=8.0):
        self.send(cmd + "\r")
        text = self.wait_prompt(timeout=timeout)
        # 真实控制台回显会夹带退格/补齐字符，保留原始文本即可作为证据
        low = text.lower()
        if "error:" in low:
            if ("wrong parameter" in low or "out of range" in low
                    or "too many parameters" in low):
                code = "PARAM_INVALID"
            elif "unrecognized command" in low:
                code = "NOT_IMPLEMENTED"
            else:
                code = "PARAM_INVALID"
            return text, 1, code
        return text, 0, ""


def main(argv=None):
    ap = argparse.ArgumentParser(description="采集 Golden Session 原始交互")
    ap.add_argument("--ws", required=True)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    import websocket  # desktop venv 提供
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    ws = websocket.create_connection(args.ws, timeout=10)
    try:
        console = Console(ws)
        banner = console.wait_prompt(timeout=45.0)
        samples = []
        for item in spec.get("samples") or []:
            for pre in item.get("pre_commands") or []:
                console.command(pre, timeout=5.0)
            cmd = item["command"]
            text, rc, code = console.command(cmd, timeout=float(item.get("timeout", 8.0)))
            sample = {
                "kind": item["kind"],
                "command": cmd,
                "output": text,
                "return_code": rc,
            }
            if rc:
                sample["error_code"] = item.get("error_code") or code
            if item.get("canonical_command"):
                sample["canonical_command"] = item["canonical_command"]
            if item.get("command_id"):
                sample["command_id"] = item["command_id"]
            if item.get("view"):
                sample["view"] = item["view"]
            samples.append(sample)
            # 回到用户视图，避免上一条进入 system-view 影响下一条
            if item.get("pre_commands"):
                for _ in item.get("return_commands") or []:
                    console.command(_, timeout=5.0)
        session = dict(spec.get("metadata") or {})
        session["samples"] = samples
        cids = []
        for sp in samples:
            cid = sp.get("command_id")
            if cid and cid not in cids:
                cids.append(cid)
        session["command_ids"] = session.get("command_ids") or cids
        Path(args.out).write_text(json.dumps(session, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print("已写入 %s（%d 条样本）" % (args.out, len(samples)))
    finally:
        try:
            ws.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
