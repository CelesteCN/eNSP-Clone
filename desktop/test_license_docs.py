# -*- coding: utf-8 -*-
"""许可证包测试：源码/冻结两种布局、完整导出与路径穿越保护。"""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

import license_docs


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class LicenseDocsTests(unittest.TestCase):
    def test_source_bundle_contents(self):
        files = license_docs.bundle_files()
        self.assertIn("THIRD_PARTY_NOTICES.md", files)
        for rel in (
            "THIRD_PARTY_LICENSES/README.md",
            "THIRD_PARTY_LICENSES/desktop/pyte-0.8.2.LICENSE",
            "THIRD_PARTY_LICENSES/desktop/LGPL-3.0.txt",
            "THIRD_PARTY_LICENSES/desktop/GPL-3.0.txt",
            "THIRD_PARTY_LICENSES/desktop/sources/pyte-0.8.2/screens.py",
            "THIRD_PARTY_LICENSES/desktop/sources/pyte-0.8.2/SHA256SUMS",
            "THIRD_PARTY_LICENSES/backend/fastapi-0.165.0.LICENSE",
            "THIRD_PARTY_LICENSES/backend/idna-3.20.LICENSE.md",
            "THIRD_PARTY_LICENSES/backend/starlette-1.10.0.LICENSE.md",
            "THIRD_PARTY_LICENSES/backend/uvicorn-0.55.0.LICENSE.md",
        ):
            self.assertIn(rel, files)
        self.assertIn("MIT License", license_docs.read_bundle_file("THIRD_PARTY_NOTICES.md"))
        self.assertIn("GNU LESSER GENERAL PUBLIC LICENSE",
                      license_docs.read_bundle_file("THIRD_PARTY_LICENSES/desktop/pyte-0.8.2.LICENSE"))
        self.assertIn("class Screen",
                      license_docs.read_bundle_file(
                          "THIRD_PARTY_LICENSES/desktop/sources/pyte-0.8.2/screens.py"))

    def test_export_bundle_copies_all_files(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "export" / "eNSP-Clone-Licenses"
            exported = license_docs.export_bundle(dest)
            self.assertEqual(exported, license_docs.bundle_files())
            root = license_docs.bundle_root()
            for rel in exported:
                self.assertEqual(_sha256(dest / rel), _sha256(root / rel), rel)
            # 重复导出会覆盖许可证目录并保持完整
            self.assertEqual(len(license_docs.export_bundle(dest)), len(exported))

    def test_cli_export(self):
        self.assertFalse(license_docs.handle_cli([]))
        with tempfile.TemporaryDirectory() as td:
            dest1 = Path(td) / "out1"
            self.assertTrue(license_docs.handle_cli(["--export-licenses=" + str(dest1)]))
            self.assertTrue((dest1 / "THIRD_PARTY_NOTICES.md").is_file())
            self.assertTrue((dest1 / "THIRD_PARTY_LICENSES/desktop/sources/pyte-0.8.2/screens.py").is_file())
            dest2 = Path(td) / "out2"
            self.assertTrue(license_docs.handle_cli(["--export-licenses", str(dest2)]))
            self.assertEqual(len(list((dest2 / "THIRD_PARTY_LICENSES").rglob("*.py"))), 9)
        with self.assertRaises(ValueError):
            license_docs.handle_cli(["--export-licenses="])

    def test_rejects_invalid_paths(self):
        for bad in ("", ".", "../README.md", "THIRD_PARTY_LICENSES/../../README.md",
                    "/etc/passwd", "..\\README.md"):
            with self.assertRaises((ValueError, FileNotFoundError)):
                license_docs.read_bundle_file(bad)
        with self.assertRaises(FileNotFoundError):
            license_docs.read_bundle_file("THIRD_PARTY_LICENSES/not-exists.txt")

    def test_frozen_layout_reads_meipass_licenses(self):
        old_meipass = getattr(sys, "_MEIPASS", None)
        try:
            with tempfile.TemporaryDirectory() as td:
                bundle = Path(td) / "licenses"
                (bundle / "THIRD_PARTY_LICENSES").mkdir(parents=True)
                (bundle / "THIRD_PARTY_NOTICES.md").write_text("notices", encoding="utf-8")
                (bundle / "THIRD_PARTY_LICENSES" / "x.txt").write_text("x", encoding="utf-8")
                sys._MEIPASS = td
                self.assertEqual(license_docs.bundle_root(), bundle)
                self.assertEqual(license_docs.read_bundle_file("THIRD_PARTY_LICENSES/x.txt"), "x")
        finally:
            if old_meipass is None:
                try:
                    del sys._MEIPASS
                except AttributeError:
                    pass
            else:
                sys._MEIPASS = old_meipass


if __name__ == "__main__":
    unittest.main(verbosity=2)
