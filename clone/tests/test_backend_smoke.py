# -*- coding: utf-8 -*-
"""后端公开冒烟测试（不依赖 Docker、设备镜像与私有命令树数据）。

在 demo 模式（ENS_CLONE_DEMO=1）下导入 FastAPI 应用，验证：

- 应用可以导入，关键路由已注册；
- 只读端点（state / health / stats / cmdtree / selfcheck）可直接调用并返回预期结构；
- OpenAPI 文档可以生成。

数据目录指向临时目录，不触碰仓库或用户真实数据。
直接运行：python clone/tests/test_backend_smoke.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLONE = ROOT / "clone"
if str(CLONE) not in sys.path:
    sys.path.insert(0, str(CLONE))

_TMP = tempfile.mkdtemp(prefix="ensp-backend-smoke-")
os.environ["ENS_CLONE_DEMO"] = "1"
os.environ["ENS_CLONE_DATA"] = _TMP

import app.main as backend  # noqa: E402


class BackendSmokeTests(unittest.TestCase):
    REQUIRED_PATHS = (
        "/api/state",
        "/api/health",
        "/api/stats",
        "/api/cmdtree",
        "/api/selfcheck",
        "/api/devices",
        "/api/links",
        "/api/scenario/export",
        "/api/scenario/import",
        "/ws/console/{dev_id}",
    )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(_TMP, ignore_errors=True)

    def test_routes_registered(self):
        paths = {getattr(r, "path", "") for r in backend.app.routes}
        missing = [p for p in self.REQUIRED_PATHS if p not in paths]
        self.assertEqual([], missing, "缺少路由: %s" % missing)

    def test_state_demo_empty_topology(self):
        s = backend.state()
        self.assertIn("topology", s)
        self.assertEqual(s["topology"]["devices"], [])
        self.assertEqual(s["topology"]["links"], [])
        self.assertEqual(s["mode"], "demo")
        self.assertTrue(s["catalog"])

    def test_health_no_devices(self):
        h = backend.health()
        self.assertEqual(h["total"], 0)
        self.assertEqual(h["ready"], 0)
        self.assertEqual(h["devices"], [])

    def test_stats_structure(self):
        st = backend.stats()
        self.assertIn("total_mb", st)
        self.assertIn("devices", st)

    def test_cmdtree_and_selfcheck(self):
        ct = backend.cmdtree()
        self.assertIn("types", ct)
        sc = backend.selfcheck()
        self.assertIn("ok", sc)
        self.assertIn("checks", sc)

    def test_openapi_generates(self):
        schema = backend.app.openapi()
        self.assertIn("/api/state", schema.get("paths", {}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
