"""软件交换机/AC 控制台的行编辑器。

VRP 控制台该有的东西：Tab 补全、上下箭头历史、左右/Home/End/Delete、
退格、? 帮助。路由器是真实 VRP，自己处理这些；这个编辑器只给
SwitchCLI / AcCLI 用。

输出走 CLI 的 self.out 列表，feed() 结束时一次性返回字符串。
"""
from __future__ import annotations


class LineEditor:
    def __init__(self, prompt, execute, help_fn, complete, out, history=None):
        self.prompt = prompt          # () -> str
        self.execute = execute        # (line) -> None
        self.help_fn = help_fn        # (buf, pos) -> None
        self.complete = complete      # (buf, pos) -> (start, [(word, desc)])
        self.out = out                # CLI 的共享输出列表
        self.history = history if history is not None else []
        self.buf = ""
        self.pos = 0
        self.hist_idx = len(self.history)
        self.saved = ""
        self.esc = ""
        self.secret = False      # 密码输入：只显示星号

    # ---------- 入口 ----------
    def feed(self, data):
        for ch in data:
            self._char(ch)
        text = "".join(self.out)
        self.out.clear()
        return text

    def _char(self, ch):
        if self.esc:
            self.esc += ch
            if ch.isalpha() or ch == "~":
                seq, self.esc = self.esc, ""
                self._escape(seq)
            return
        if ch == "\x1b":
            self.esc = "\x1b"
            return
        if ch in ("\r", "\n"):
            self._enter()
            return
        if ch in ("\x7f", "\b"):
            self._backspace()
            return
        if ch == "\t":
            self._complete()
            return
        if ch == "?":
            self._help()
            return
        if ch == "\x03":                 # Ctrl+C
            self.buf = ""
            self.pos = 0
            self.out.append("^C\r\n")
            self.out.append(self.prompt() + " ")
            return
        if ch == "\x01":                 # Ctrl+A / Home
            self.pos = 0
            self._redraw()
            return
        if ch == "\x05":                 # Ctrl+E / End
            self.pos = len(self.buf)
            self._redraw()
            return
        if ch >= " ":
            self.buf = self.buf[:self.pos] + ch + self.buf[self.pos:]
            self.pos += 1
            self._redraw()

    def _escape(self, seq):
        if seq.endswith("A"):
            self._hist_up()
        elif seq.endswith("B"):
            self._hist_down()
        elif seq.endswith("C"):
            if self.pos < len(self.buf):
                self.pos += 1
                self._redraw()
        elif seq.endswith("D"):
            if self.pos > 0:
                self.pos -= 1
                self._redraw()
        elif seq in ("\x1b[H", "\x1b[1~", "\x1b[7~"):
            self.pos = 0
            self._redraw()
        elif seq in ("\x1b[F", "\x1b[4~", "\x1b[8~"):
            self.pos = len(self.buf)
            self._redraw()
        elif seq == "\x1b[3~":
            if self.pos < len(self.buf):
                self.buf = self.buf[:self.pos] + self.buf[self.pos + 1:]
                self._redraw()

    # ---------- 编辑 ----------
    def _enter(self):
        self.out.append("\r\n")
        line, self.buf = self.buf, ""
        self.pos = 0
        if line.strip():
            self.history.append(line.rstrip())
            self.hist_idx = len(self.history)
            self.saved = ""
            self.execute(line)
        self.out.append(self.prompt() + " ")

    def _backspace(self):
        if self.pos > 0:
            self.buf = self.buf[:self.pos - 1] + self.buf[self.pos:]
            self.pos -= 1
            self._redraw()

    def _redraw(self):
        shown = "*" * len(self.buf) if self.secret else self.buf
        self.out.append("\r")
        self.out.append(self.prompt() + " " + shown + "\x1b[K")
        back = len(self.buf) - self.pos
        if back > 0:
            self.out.append(f"\x1b[{back}D")

    # ---------- 历史 ----------
    def _hist_up(self):
        if not self.history:
            return
        if self.hist_idx == len(self.history):
            self.saved = self.buf
        if self.hist_idx > 0:
            self.hist_idx -= 1
        self.buf = self.history[self.hist_idx]
        self.pos = len(self.buf)
        self._redraw()

    def _hist_down(self):
        if not self.history:
            return
        if self.hist_idx < len(self.history) - 1:
            self.hist_idx += 1
            self.buf = self.history[self.hist_idx]
        else:
            self.hist_idx = len(self.history)
            self.buf = self.saved
        self.pos = len(self.buf)
        self._redraw()

    # ---------- 补全 / 帮助 ----------
    def _complete(self):
        start, cands = self.complete(self.buf, self.pos)
        if not cands:
            return
        token = self.buf[start:self.pos]
        if len(cands) == 1:
            word = cands[0][0]
            self.buf = self.buf[:start] + word + " " + self.buf[self.pos:]
            self.pos = start + len(word) + 1
            self._redraw()
            return
        common = cands[0][0]
        for w, _ in cands[1:]:
            while common and not w.startswith(common):
                common = common[:-1]
        if len(common) > len(token):
            self.buf = self.buf[:start] + common + self.buf[self.pos:]
            self.pos = start + len(common)
            self._redraw()
            return
        self.out.append("\r\n")
        for word, desc in cands:
            self.out.append(f"  {word:<24} {desc}\r\n")
        self._redraw()

    def _help(self):
        self.help_fn(self.buf, self.pos)
