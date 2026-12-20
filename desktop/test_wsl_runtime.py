# -*- coding: utf-8 -*-
"""运行管理器纯逻辑与分层预检测试（不依赖真实 WSL 状态）。"""
import copy
import os
import pathlib
import tempfile
import unittest

import wsl_runtime


def healthy_probe():
    checks = {
        "KERNEL": "6.6.123.2-microsoft-standard-WSL2", "KVM": "yes", "TUN": "yes",
        "CPU_VIRT": "yes", "KVM_CONFIG": "y", "TIPC_CONFIG": "y", "TIPC": "ok",
        "QEMU": "/usr/bin/qemu-system-x86_64", "DOCKER": "/usr/bin/dockerd",
        "DOCKERD_RUNNING": "no", "BACKEND": "yes",
    }
    return {
        "windows": {"is_windows": True, "build": 26300, "is_64bit": True,
                    "arch": "AMD64", "product": "Windows 11 Pro"},
        "wsl_exe": r"C:\Windows\System32\wsl.exe",
        "features": {"wsl_exe": True, "vmcompute_exe": True, "lxss_dir": True,
                     "lxcore_sys": True, "vmcompute_state": "RUNNING"},
        "reboot_pending": False,
        "wsl_version": {"ok": True, "version": "2.7.3.0", "tuple": (2, 7, 3, 0), "raw": ""},
        "wsl_list": {"rc": 0, "out": "ensp-clone\n", "err": "", "distros": ["ensp-clone"]},
        "distros": ["ensp-clone"],
        "selected": "ensp-clone",
        "selected_dedicated": True,
        "backend_alive": False,
        "distro_checks": checks,
    }


class EnvironmentClassificationTests(unittest.TestCase):
    def codes(self, report, kind="errors"):
        return [d["code"] for d in report.get(kind, [])]

    def test_healthy(self):
        rep = wsl_runtime.classify_environment(healthy_probe())
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["kvm_ok"])
        self.assertEqual(self.codes(rep), [])
        self.assertEqual(self.codes(rep, "warnings"), [])

    def test_windows_too_old(self):
        p = healthy_probe(); p["windows"]["build"] = 19045
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertIn("E-WINDOWS-UNSUPPORTED", self.codes(rep))

    def test_wsl_not_installed(self):
        p = healthy_probe(); p["wsl_exe"] = ""; p["wsl_list"]["rc"] = 127
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertEqual(self.codes(rep), ["E-WSL-NOT-INSTALLED"])

    def test_wsl_feature_disabled(self):
        p = healthy_probe(); p["wsl_list"]["rc"] = 1; p["wsl_list"]["err"] = "service unavailable"
        p["features"]["vmcompute_exe"] = False; p["features"]["vmcompute_state"] = "MISSING"
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertEqual(self.codes(rep), ["E-WSL-FEATURE-DISABLED"])
        self.assertIn("管理员", rep["errors"][0]["action"])

    def test_reboot_pending(self):
        p = healthy_probe(); p["wsl_list"]["rc"] = 1; p["wsl_list"]["err"] = "not ready"
        p["reboot_pending"] = True
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertIn("E-REBOOT-PENDING", self.codes(rep))

    def test_virtualization_disabled(self):
        p = healthy_probe(); p["wsl_list"]["rc"] = 1; p["wsl_list"]["err"] = "HCS_E_HYPERV_NOT_INSTALLED"
        p["wmi"] = {"ok": True, "hypervisor_present": False, "virt_firmware": False, "slat": False}
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertIn("E-VIRTUALIZATION-DISABLED", self.codes(rep))

    def test_wsl_unavailable_unknown(self):
        p = healthy_probe(); p["wsl_list"]["rc"] = 1; p["wsl_list"]["err"] = "some unexpected failure"
        p["wmi"] = {"ok": True, "hypervisor_present": True, "virt_firmware": False, "slat": False}
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertEqual(self.codes(rep), ["E-WSL-UNAVAILABLE"])

    def test_wsl_version_old(self):
        p = healthy_probe(); p["wsl_version"] = {"ok": True, "version": "1.2.3.0", "tuple": (1, 2, 3, 0), "raw": ""}
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertIn("E-WSL-VERSION-UNSUPPORTED", self.codes(rep))

    def test_distro_missing(self):
        p = healthy_probe(); p["distros"] = ["Ubuntu-26.04"]
        p["wsl_list"]["distros"] = ["Ubuntu-26.04"]
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertEqual(self.codes(rep), ["E-DISTRO-MISSING"])

    def test_legacy_fallback_warning(self):
        p = healthy_probe(); p["distros"] = ["Ubuntu-26.04"]
        p["wsl_list"]["distros"] = ["Ubuntu-26.04"]
        p["selected"] = "Ubuntu-26.04"; p["selected_dedicated"] = False
        rep = wsl_runtime.classify_environment(p)
        self.assertTrue(rep["ok"])
        self.assertIn("W-LEGACY-DISTRO-FALLBACK", self.codes(rep, "warnings"))

    def test_tipc_missing(self):
        p = healthy_probe(); p["distro_checks"]["TIPC"] = "no"; p["distro_checks"]["TIPC_CONFIG"] = ""
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertIn("E-TIPC-UNAVAILABLE", self.codes(rep))

    def test_kvm_missing_nested_warning_not_blocker(self):
        p = healthy_probe(); p["distro_checks"]["KVM"] = "no"
        rep = wsl_runtime.classify_environment(p)
        self.assertTrue(rep["ok"])
        self.assertFalse(rep["kvm_ok"])
        self.assertIn("W-NESTED-VIRTUALIZATION", self.codes(rep, "warnings"))

    def test_kvm_missing_kernel_config(self):
        p = healthy_probe(); p["distro_checks"]["KVM"] = "no"; p["distro_checks"]["KVM_CONFIG"] = "n"
        rep = wsl_runtime.classify_environment(p)
        self.assertIn("W-KERNEL-KVM-MISSING", self.codes(rep, "warnings"))

    def test_missing_images_from_selfcheck(self):
        p = healthy_probe()
        p["selfcheck"] = {"ok": False, "checks": [
            {"name": "Docker", "ok": True, "detail": "29.1.3"},
            {"name": "镜像 localhost/ensp-pc:1.0.0", "ok": False, "detail": "未加载"},
            {"name": "镜像 localhost/ensp-svrp:1.0.0", "ok": False, "detail": "未加载"},
        ]}
        rep = wsl_runtime.classify_environment(p)
        self.assertFalse(rep["ok"])
        self.assertIn("E-IMAGES-MISSING", self.codes(rep))
        diag = next(d for d in rep["errors"] if d["code"] == "E-IMAGES-MISSING")
        self.assertIn("localhost/ensp-pc:1.0.0", diag["message"])
        self.assertIn("localhost/ensp-svrp:1.0.0", diag["message"])

    def test_docker_down_selfcheck(self):
        p = healthy_probe()
        p["selfcheck"] = {"ok": False, "checks": [{"name": "Docker", "ok": False, "detail": "connect failed"}]}
        rep = wsl_runtime.classify_environment(p)
        self.assertIn("E-DOCKER-UNAVAILABLE", self.codes(rep))

    def test_diagnostic_format_and_log(self):
        old = os.environ.get("ENSP_DIAG_DIR")
        with tempfile.TemporaryDirectory() as d:
            os.environ["ENSP_DIAG_DIR"] = d
            try:
                diag = wsl_runtime.set_last_error(
                    wsl_runtime.make_diag("E-TIPC-UNAVAILABLE", details="KERNEL=test TIPC=no"))
                text = wsl_runtime.format_diag(diag)
                self.assertIn("错误代码: E-TIPC-UNAVAILABLE", text)
                self.assertIn("处理:", text)
                self.assertTrue(pathlib.Path(diag["log"]).exists())
                self.assertEqual(wsl_runtime.LAST_ERROR["code"], "E-TIPC-UNAVAILABLE")
            finally:
                if old is None:
                    os.environ.pop("ENSP_DIAG_DIR", None)
                else:
                    os.environ["ENSP_DIAG_DIR"] = old


class WslRuntimeTests(unittest.TestCase):
    def test_merge_wslconfig_preserves_unknown_and_backs_up(self):
        orig = "[wsl2]\nkernel=D:\\\\old\\\\kernel\nmemory=10GB\n\n[experimental]\nautoMemoryReclaim=gradual\n"
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / ".wslconfig"
            p.write_text(orig, encoding="utf-8")
            res = wsl_runtime.merge_wslconfig(
                p, {"kernel": r"D:\test\kernel", "nestedVirtualization": "true"})
            self.assertTrue(res["changed"])
            self.assertTrue(pathlib.Path(res["backup"]).exists())
            self.assertEqual(pathlib.Path(res["backup"]).read_text(encoding="utf-8"), orig)
            text = p.read_text(encoding="utf-8")
            self.assertIn("kernel=D:\\\\test\\\\kernel", text)
            self.assertIn("nestedVirtualization=true", text)
            self.assertIn("memory=10GB", text)
            self.assertIn("autoMemoryReclaim=gradual", text)
            res2 = wsl_runtime.merge_wslconfig(
                p, {"kernel": r"D:\test\kernel", "nestedVirtualization": "true"})
            self.assertFalse(res2["changed"])

    def test_merge_creates_missing_section(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / ".wslconfig"
            p.write_text("[experimental]\nsparseVhd=true\n", encoding="utf-8")
            res = wsl_runtime.merge_wslconfig(p, {"kernel": "K", "nestedVirtualization": "true"})
            self.assertTrue(res["changed"])
            text = p.read_text(encoding="utf-8")
            self.assertIn("[wsl2]", text)
            self.assertIn("kernel=K", text)
            self.assertIn("nestedVirtualization=true", text)
            self.assertIn("sparseVhd=true", text)

    def test_no_backend_env_short_circuits(self):
        old = os.environ.get("ENSP_NO_BACKEND")
        os.environ["ENSP_NO_BACKEND"] = "1"
        try:
            self.assertFalse(wsl_runtime.backend_alive())
            self.assertFalse(wsl_runtime.start_backend())
        finally:
            if old is None:
                os.environ.pop("ENSP_NO_BACKEND", None)
            else:
                os.environ["ENSP_NO_BACKEND"] = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
