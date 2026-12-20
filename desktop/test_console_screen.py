# -*- coding: utf-8 -*-
"""控制台缩放：放大再缩小后，滚动内容必须连续。"""

import unittest

import pyte

import console_screen


def make(lines, rows=30, cols=100):
    screen = pyte.HistoryScreen(cols, rows, history=2000)
    stream = pyte.Stream(screen)
    for i in range(lines):
        stream.feed(f"line {i}\r\n")
    stream.feed("<ACC1> dis ?\r\n")
    for i in range(8):
        stream.feed(f"  cmd{i} desc\r\n")
    stream.feed("<ACC1> ")
    return screen, stream


def content(lines):
    out = list(lines)
    while out and not out[-1].strip():
        out.pop()
    return out


def max_gap(lines):
    rows = [i for i, line in enumerate(lines) if line.strip()]
    return max((b - a for a, b in zip(rows, rows[1:])), default=0)


class TestConsoleResize(unittest.TestCase):
    def test_enlarge_then_shrink_keeps_lines(self):
        screen, stream = make(50)
        screen, stream = console_screen.rebuild(screen, 60, 100, 2000)
        screen, stream = console_screen.rebuild(screen, 30, 100, 2000)
        stream.feed("\r\nError: Incomplete command found at '^' position.\r\n<ACC1> ")
        lines = content(console_screen.screen_lines(screen))
        self.assertLessEqual(max_gap(lines), 1)
        self.assertEqual(lines[-1], "<ACC1>")
        self.assertEqual(lines[-2],
                         "Error: Incomplete command found at '^' position.")

    def test_shrink_only_keeps_tail(self):
        screen, stream = make(50)
        screen, stream = console_screen.rebuild(screen, 20, 100, 2000)
        lines = content(console_screen.screen_lines(screen))
        self.assertIn("<ACC1>", lines[-1])
        self.assertIn("cmd7 desc", lines[-2])
        self.assertLessEqual(max_gap(lines), 1)
        self.assertEqual(screen.lines, 20)

    def test_grow_does_not_pad_middle(self):
        screen, stream = make(10)
        screen, stream = console_screen.rebuild(screen, 50, 100, 2000)
        lines = content(console_screen.screen_lines(screen))
        self.assertLessEqual(max_gap(lines), 1)
        self.assertEqual(lines[-1], "<ACC1>")


if __name__ == "__main__":
    unittest.main(verbosity=2)
