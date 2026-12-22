# -*- coding: utf-8 -*-
"""一个假的 VRP 设备（TCP 控制台服务）。

用途：
  1. 没有真机时，也能验证「采集 -> 命令树 -> ? 渲染 -> 命令解析」整条链路；
  2. 给 ensp-clone 写单元测试当替身；
  3. 演示树文件的格式。

它不是 VRP 仿真，只是一个忠实的「? 协议」替身：
支持 ? 补全、视图跳转（user/system/interface）、参数位、错误提示。
"""

import socket
import socketserver
import threading

from .model import HELP_GAP, HELP_INDENT

# 命令表：dict = 有子命令；str = 叶子命令（说明文字）
# 特殊键 "__param__" = 参数位，值为 (spec, 说明)
COMMANDS = {
    "user": {
        "display": {
            "ap": {
                "all": "All AP information",
                "online-fail-record": "AP online fail records",
            },
            "version": "Display version information",
            "interface": {"brief": "Brief information of interfaces"},
            "current-configuration": "Display the current configuration",
            "vlan": {"all": "All VLAN information"},
        },
        "system-view": "Enter system view",
        "save": "Save the configuration",
        "reboot": "Reboot the system",
        "quit": "Exit current view",
        "return": "Return to the previous view",
    },
    "system": {
        "display": {
            "current-configuration": "Display the current configuration",
            "interface": {"brief": "Brief information of interfaces"},
        },
        "interface": {
            "__param__": ("<G|E|M>...", "Interface name"),
        },
        "vlan": {
            "__param__": ("<1-4094>", "VLAN ID"),
            "batch": {"__param__": ("<1-4094>...", "VLAN ID")},
        },
        "ip": {
            "route-static": {
                "__param__": ("<ip-address> <mask> <ip-address>", "Static route"),
            },
        },
        "quit": "Exit current view",
        "return": "Return to the previous view",
    },
    "interface": {
        "display": {
            "current-configuration": "Display the current configuration",
            "this": "Display the configuration of the current interface",
        },
        "description": {"__param__": ("<text>", "Interface description")},
        "ip": {"address": {"__param__": ("<ip-address> <mask>", "IP address of interface")}},
        "undo": {"shutdown": "Undo the shutdown command"},
        "quit": "Exit current view",
        "return": "Return to the previous view",
    },
}

# 中间节点的说明（VRP 在 ? 列表里也会显示）
NODE_DESC = {
    "display": "Display information",
    "display.ap": "AP information",
    "display.interface": "Interface information",
    "display.vlan": "VLAN information",
    "interface": "Interface configuration",
    "vlan": "VLAN configuration",
    "ip": "IP configuration",
    "ip.route-static": "Static route configuration",
}

INTERFACES = ["GigabitEthernet0/0/1", "GigabitEthernet0/0/2"]


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        sock = self.request
        sock.settimeout(0.5)
        state = {"view": "user", "stack": [], "iface": "GigabitEthernet0/0/1"}
        sock.sendall(
            b"Huawei Versatile Routing Platform Software\r\n"
            b"VRP (R) software, Version 5.170 (AC6605 V200R019)\r\n"
            b"Copyright (C) 2000-2020 HUAWEI TECH CO., LTD\r\n"
        )
        sock.sendall(self.server.render_prompt(state).encode())
        buf = b""
        while True:
            try:
                data = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                cmd = line.decode("utf-8", "replace").strip("\r")
                if cmd == "":
                    continue
                out = self.server.handle_cmd(cmd, state)
                if out:
                    sock.sendall(out.encode())
                sock.sendall(self.server.render_prompt(state).encode())


class MockVrpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        super().__init__((host, port), _Handler)
        self._lock = threading.Lock()

    # ---------- prompt ----------
    def render_prompt(self, state) -> str:
        view = state["view"]
        if view == "user":
            return "<Mock> "
        if view == "system":
            return "[Mock] "
        if view == "interface":
            return "[Mock-" + state.get("iface", "GigabitEthernet0/0/1") + "] "
        return "<Mock> "

    # ---------- 命令处理 ----------
    def handle_cmd(self, cmd: str, state) -> str:
        with self._lock:
            if cmd.endswith("?"):
                return self.help(cmd[:-1].strip(), state)
            return self.run(cmd, state)

    def _table(self, state):
        return COMMANDS.get(state["view"], COMMANDS["user"])

    def help(self, prefix: str, state) -> str:
        tokens = prefix.split()
        table = self._table(state)
        path, last = tokens[:-1], (tokens[-1] if tokens else "")
        for t in path:
            nxt = table.get(t)
            if not isinstance(nxt, dict):
                return "Error: Unrecognized command found at '^' position.\r\n"
            table = nxt
        exact = table.get(last) if last else None
        rows = []
        if isinstance(exact, str):
            # 命令已完整 -> <cr>
            return " " * HELP_INDENT + "<cr>\r\n"
        if isinstance(exact, dict):
            base = ".".join(path)
            for k, v in exact.items():
                if k == "__param__":
                    continue
                rows.append((k, v if isinstance(v, str) else NODE_DESC.get(base + "." + k, "")))
            param = exact.get("__param__")
            if param:
                rows.append(param)
        else:
            base = ".".join(path)
            for k, v in table.items():
                if k == "__param__":
                    continue
                if k.lower().startswith(last.lower()):
                    rows.append((k, v if isinstance(v, str) else NODE_DESC.get(base + "." + k, "")))
            if not rows:
                param = table.get("__param__")
                if param:
                    rows.append(param)
        if not rows:
            return "Error: Unrecognized command found at '^' position.\r\n"
        width = max(len(r[0]) for r in rows)
        col = HELP_INDENT + width + HELP_GAP
        out = []
        for name, desc in rows:
            out.append(" " * HELP_INDENT + name.ljust(col - HELP_INDENT) + (desc or ""))
        return "\r\n".join(out) + "\r\n"

    def run(self, cmd: str, state) -> str:
        tokens = cmd.split()
        table = self._table(state)
        node = None
        if tokens == ["system-view"]:
            state["stack"].append("system")
            state["view"] = "system"
            return "Info: Enter system view.\r\n"
        if tokens[:2] == ["display", "interface"] and len(tokens) == 3 and tokens[2] == "brief":
            return self._brief(state)
        if tokens[0] == "interface" and len(tokens) >= 2:
            state["stack"].append("interface")
            state["view"] = "interface"
            state["iface"] = tokens[1]
            return "Info: Enter interface view.\r\n"
        for i, t in enumerate(tokens):
            if t in ("quit", "return"):
                return self._leave(state)
            if t == "display" and len(tokens) == 2 and tokens[1] == "interface":
                return self._brief(state)
            if t == "display" and len(tokens) == 2 and tokens[1] == "version":
                return ("Huawei Versatile Routing Platform Software\r\n"
                        "VRP (R) software, Version 5.170 (AC6605 V200R019)\r\n")
            cand = {k: v for k, v in (table.items() if node is None else node.items()) if k != "__param__"}
            if t in cand:
                node = cand[t]
                if t == "interface" and i + 1 < len(tokens):
                    state["iface"] = tokens[i + 1]
                continue
            if "__param__" in (table if node is None else node):
                return "Info: The command is accepted.\r\n"
            return "Error: Unrecognized command found at '^' position.\r\n"
        if isinstance(node, dict):
            return "Error: Incomplete command found at '^' position.\r\n"
        return "Info: The command is accepted.\r\n"

    def _leave(self, state) -> str:
        if state["stack"]:
            state["stack"].pop()
        state["view"] = state["stack"][-1] if state["stack"] else "user"
        return ""

    def _brief(self, state) -> str:
        lines = ["Interface                   PHY     Protocol InUti OutUti inErrors outErrors"]
        for name in INTERFACES:
            lines.append("%-27s up       up       0%%    0%%    0       0" % name)
        return "\r\n".join(lines) + "\r\n"


def serve(host: str = "127.0.0.1", port: int = 0):
    """启动 mock 设备，返回 (server, 实际端口)。"""
    srv = MockVrpServer(host, port)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, srv.server_address[1]


if __name__ == "__main__":
    import time

    s, p = serve(port=2001)
    print("mock VRP 监听 %s:%d" % (s.server_address[0], p))
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        s.shutdown()
