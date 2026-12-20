# -*- coding: utf-8 -*-
"""路径解析测试：安装状态文件、环境变量覆盖与冻结程序布局（含无 D 盘回退逻辑）。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

import app_paths


class AppPathsTests(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in (
            "ENSP_CLONE_DATA_DIR", "ENSP_CLONE_INSTALL_DIR",
            "ENSP_CLONE_STATE_FILE", "ENSP_CLONE_KERNEL_PATH")}
        for k in self._env:
            os.environ.pop(k, None)
        self._frozen = getattr(sys, "frozen", None)
        self._exe = sys.executable

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if self._frozen is None:
            try:
                del sys.frozen
            except AttributeError:
                pass
        else:
            sys.frozen = self._frozen
        sys.executable = self._exe

    def test_env_overrides(self):
        os.environ["ENSP_CLONE_DATA_DIR"] = r"C:\Temp\data"
        os.environ["ENSP_CLONE_INSTALL_DIR"] = r"C:\Temp\inst"
        os.environ["ENSP_CLONE_KERNEL_PATH"] = r"C:\Temp\k"
        self.assertEqual(app_paths.data_root(), Path(r"C:\Temp\data"))
        self.assertEqual(app_paths.install_dir(), Path(r"C:\Temp\inst"))
        self.assertEqual(app_paths.kernel_path(), Path(r"C:\Temp\k"))

    def test_state_file_fields(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "inst"
            (root / "wsl").mkdir(parents=True)
            data = Path(td) / "data"
            state = root / "wsl" / "install-state.ini"
            state.write_text(
                "install_dir=%s\nuser_data_dir=%s\nkernel_file=%s\n" % (
                    root, data, root / "wsl" / "bzImage-wsl-tipc-kvm"),
                encoding="utf-8")
            os.environ["ENSP_CLONE_STATE_FILE"] = str(state)
            self.assertEqual(app_paths.install_dir(), root)
            self.assertEqual(app_paths.data_root(), data)
            self.assertEqual(app_paths.kernel_path(),
                             root / "wsl" / "bzImage-wsl-tipc-kvm")

    def test_frozen_layout_resolves_sibling_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = (Path(td) / "eNSP-Clone").resolve()
            (root / "app").mkdir(parents=True)
            (root / "wsl").mkdir(parents=True)
            exe = root / "app" / "eNSP-Clone.exe"
            exe.write_bytes(b"exe")
            (root / "wsl" / "install-state.ini").write_text(
                "install_dir=%s\nuser_data_dir=%s\n" % (root, root),
                encoding="utf-8")
            sys.frozen = True
            sys.executable = str(exe)
            self.assertEqual(app_paths.install_dir(), root)
            self.assertEqual(app_paths.data_root(), root)
            self.assertEqual(app_paths.kernel_path(),
                             root / "wsl" / "bzImage-wsl-tipc-kvm")

    def test_frozen_layout_without_state_uses_exe_parent(self):
        with tempfile.TemporaryDirectory() as td:
            # tempfile may return a Windows 8.3 short path (e.g. RUNNER~1);
            # install_dir() resolves sys.executable, so compare resolved roots.
            root = (Path(td) / "eNSP-Clone").resolve()
            (root / "app").mkdir(parents=True)
            exe = root / "app" / "eNSP-Clone.exe"
            exe.write_bytes(b"exe")
            sys.frozen = True
            sys.executable = str(exe)
            self.assertEqual(app_paths.install_dir(), root)
            # data_root falls back to the product default root (D drive path when present)
            # or LocalAppData; either way it must be absolute, not the frozen temp dir.
            self.assertTrue(app_paths.data_root().is_absolute())


if __name__ == "__main__":
    unittest.main(verbosity=2)
