# -*- coding: utf-8 -*-
"""回归测试：run_tests 子进程强制 UTF-8，避免英文 Windows cp1252 打印中文失败。"""
import os
import subprocess
import sys
import unittest

import run_tests


class RunTestsEncodingTests(unittest.TestCase):
    def test_child_env_forces_utf8(self):
        old_io = os.environ.get("PYTHONIOENCODING")
        old_utf8 = os.environ.get("PYTHONUTF8")
        try:
            os.environ["PYTHONIOENCODING"] = "cp1252"
            os.environ["PYTHONUTF8"] = "0"
            env = run_tests.child_env({"ENSP_TEST_EXTRA": "1"})
            self.assertEqual(env["PYTHONIOENCODING"], "utf-8")
            self.assertEqual(env["PYTHONUTF8"], "1")
            self.assertEqual(env["ENSP_TEST_EXTRA"], "1")
            r = subprocess.run(
                [sys.executable, "-c", "print('对话框 许可证')"],
                env=env, capture_output=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("对话框 许可证", r.stdout.decode("utf-8"))
        finally:
            if old_io is None:
                os.environ.pop("PYTHONIOENCODING", None)
            else:
                os.environ["PYTHONIOENCODING"] = old_io
            if old_utf8 is None:
                os.environ.pop("PYTHONUTF8", None)
            else:
                os.environ["PYTHONUTF8"] = old_utf8


if __name__ == "__main__":
    unittest.main(verbosity=2)
