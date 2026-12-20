# -*- coding: utf-8 -*-
"""发布产物校验工具测试（标准库 unittest）。"""
import tempfile
import unittest
import zipfile
from pathlib import Path

import verify_release_artifacts as v


def make_root(base: Path):
    root = base / "repo"
    (root / "THIRD_PARTY_LICENSES").mkdir(parents=True)
    (root / "installer").mkdir(parents=True)
    (root / "THIRD_PARTY_NOTICES.md").write_bytes(b"notices\n")
    (root / "THIRD_PARTY_LICENSES" / "a.LICENSE").write_bytes(b"license a\n")
    (root / "installer" / "OFFLINE_INSTALL_README.txt").write_bytes(b"readme\n")
    return root


def make_zip(path: Path, root: Path, extra=None, notice_bytes=None):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as z:
        z.writestr("eNSP-Clone-Setup.exe", b"setup")
        z.writestr("eNSP-Clone-Payload.dat", b"payload")
        z.writestr("安装说明.txt", (root / "installer" / "OFFLINE_INSTALL_README.txt").read_bytes())
        z.writestr("THIRD_PARTY_NOTICES.md", notice_bytes if notice_bytes is not None else b"notices\n")
        for p in sorted((root / "THIRD_PARTY_LICENSES").rglob("*")):
            if p.is_file():
                z.writestr("THIRD_PARTY_LICENSES/" + p.relative_to(root / "THIRD_PARTY_LICENSES").as_posix(), p.read_bytes())
        for name, data in (extra or {}).items():
            z.writestr(name, data)


class ReleaseVerifierTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)
        self.root = make_root(self.base)
        self.zip = self.base / "release.zip"
        self.setup = self.base / "setup.exe"
        self.payload = self.base / "payload.dat"
        self.setup.write_bytes(b"setup")
        self.payload.write_bytes(b"payload")

    def tearDown(self):
        self.td.cleanup()

    def test_valid_zip_full(self):
        make_zip(self.zip, self.root)
        errors, info = v.verify_zip_archive(
            self.zip, self.root, self.setup, self.payload, full=True, require_minimum=False)
        self.assertEqual(errors, [])
        self.assertEqual(info["entries"], 5)
        self.assertEqual(info["license_files"], 1)
        self.assertEqual(info["payload_sha256"], v.sha256_file(self.payload))

    def test_extra_and_wrong_content(self):
        make_zip(self.zip, self.root, extra={"private.txt": "secret"})
        errors, _ = v.verify_zip_archive(self.zip, self.root, require_minimum=False)
        self.assertTrue(any("多余条目" in e for e in errors), errors)
        make_zip(self.zip, self.root, notice_bytes=b"tampered")
        errors, _ = v.verify_zip_archive(self.zip, self.root, require_minimum=False)
        self.assertTrue(any("许可证内容不一致" in e for e in errors), errors)

    def test_local_payload_mismatch(self):
        make_zip(self.zip, self.root)
        other = self.base / "other.dat"
        other.write_bytes(b"different")
        errors, _ = v.verify_zip_archive(self.zip, self.root, payload_local=other,
                                         full=True, require_minimum=False)
        self.assertTrue(any("payload 大小不一致" in e for e in errors), errors)

    def test_compare_license_tree(self):
        out = self.base / "export"
        (out / "THIRD_PARTY_LICENSES").mkdir(parents=True)
        (out / "THIRD_PARTY_NOTICES.md").write_bytes(b"notices\n")
        (out / "THIRD_PARTY_LICENSES" / "a.LICENSE").write_bytes(b"license a\n")
        errors, count = v.compare_license_tree(self.root, out, require_minimum=False)
        self.assertEqual(errors, [])
        self.assertEqual(count, 2)
        (out / "THIRD_PARTY_LICENSES" / "a.LICENSE").write_bytes(b"changed\n")
        errors, _ = v.compare_license_tree(self.root, out, require_minimum=False)
        self.assertTrue(any("内容不一致" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main(verbosity=2)
