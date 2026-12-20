# -*- coding: utf-8 -*-
"""极简 TCP 控制台客户端。

eNSP / eNSP Pro / 各类克隆模拟器，每台设备的控制台基本都是一个本地 TCP 端口
（eNSP 经典是 2000+n，eNSP Pro 也类似）。本模块不依赖 telnetlib，
用普通 socket 就能连，顺带把「回显剥离」和「prompt 识别」一起做了。
"""

import re
import socket
import time
from typing import Optional

# 行尾的 prompt：<WAC1> / [WAC1] / [WAC1-GigabitEthernet0/0/1]
PROMPT_RE = re.compile(r"([<\[][^\r\n\]>]*[\]>])[ \t]*$")
LEAD_PROMPT_RE = re.compile(r"^[<\[][^\r\n\]>]*[\>][ \t]*")


class ConsoleError(Exception):
    pass


class Console:
    def __init__(self, host: str = "127.0.0.1", port: int = 2000, timeout: float = 8.0,
                 encoding: str = "utf-8", connect_timeout: float = 10.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.encoding = encoding
        self.connect_timeout = connect_timeout
        self.sock: Optional[socket.socket] = None
        self._buf = ""
        self.prompt = ""
        self.last_timeout = False

    # ---------- 连接 ----------
    def connect(self) -> str:
        self.sock = socket.create_connection((self.host, self.port), timeout=self.connect_timeout)
        self.sock.settimeout(0.3)
        # 读掉 banner；read_until_prompt 内部会把真正的 prompt 写进 self.prompt
        self.read_until_prompt()
        return self.prompt

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def __enter__(self) -> "Console":
        if self.sock is None:
            self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------- 底层 ----------
    def _recv(self) -> str:
        if self.sock is None:
            raise ConsoleError("未连接")
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return ""
        if not data:
            raise ConsoleError("对端关闭了连接")
        return data.decode(self.encoding, errors="replace")

    def send(self, cmd: str) -> None:
        if self.sock is None:
            raise ConsoleError("未连接")
        self.sock.sendall((cmd + "\r\n").encode(self.encoding, errors="replace"))

    def read_until_prompt(self, timeout: Optional[float] = None) -> str:
        """读到 prompt 为止，返回去掉尾部 prompt 的正文。"""
        deadline = time.time() + (timeout or self.timeout)
        self.last_timeout = False
        while True:
            matches = list(PROMPT_RE.finditer(self._buf))
            if matches:
                # 取最后一个 prompt（正文里可能也有 <...> 之类的字符）
                m = matches[-1]
                out = self._buf[: m.start()]
                self._buf = self._buf[m.end():]
                self.prompt = m.group(1)
                return out
            if time.time() > deadline:
                out = self._buf
                self._buf = ""
                self.last_timeout = True
                return out
            chunk = self._recv()
            if chunk:
                self._buf += chunk

    # ---------- 高层 ----------
    def exec(self, cmd: str) -> str:
        """执行一条命令，返回去掉回显后的输出。"""
        self.send(cmd)
        out = self.read_until_prompt()
        return self._strip_echo(out, cmd)

    def _strip_echo(self, out: str, cmd: str) -> str:
        s = out
        m = LEAD_PROMPT_RE.match(s)
        if m:
            s = s[m.end():]
        s = s.lstrip("\r\n")
        if cmd and s.startswith(cmd):
            s = s[len(cmd):]
        return s.strip("\r\n")


class CallbackConsole:
    """把 ensp-clone 自己的设备会话包装成 Console 接口（进程内采集）。

    你的 App 未必会开 TCP 控制台。如果设备对象本身就有「执行命令 -> 输出文本」
    的方法，直接用它做采集，不用改网络层：

        console = CallbackConsole(
            executor=lambda cmd: device.cli(cmd),      # 返回输出文本（不含 prompt）
            prompt_getter=lambda: device.prompt,        # 返回当前 prompt
        )
        tree = Harvester(console, model="S5720").harvest()
    """

    def __init__(self, executor, prompt_getter=None):
        self._executor = executor
        self._prompt_getter = prompt_getter or (lambda: "")
        self.prompt = ""
        self.last_timeout = False

    def connect(self) -> str:
        self.prompt = self._prompt_getter()
        return self.prompt

    def exec(self, cmd: str) -> str:
        out = self._executor(cmd)
        self.prompt = self._prompt_getter()
        return out or ""

    def close(self) -> None:
        pass

    def __enter__(self) -> "CallbackConsole":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()
