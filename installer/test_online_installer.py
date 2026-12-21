# -*- coding: utf-8 -*-
"""在线安装器下载/续传/重试/SHA-256/磁盘检查/HTTP 错误回归测试（仅标准库）。

使用合成微型 Payload 与本地 HTTP Range 测试服务器编译同源 Setup.exe，验证：
- 正常下载、分卷合并、逐条目哈希校验（--dry-run）
- 连接中断后的 HTTP Range 续传与跨进程断点续传
- 服务器 500 重试、302 重定向
- 分卷哈希损坏时删除重下；ETag 变化时从头重下
- 404 不无限重试；磁盘空间不足在联网前明确报 E-DISK-SPACE
- 离线同目录 Payload 优先模式不受影响
"""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MAGIC = b"ENSPPK1\x00"
CSC = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"


def load_builder():
    spec = importlib.util.spec_from_file_location("build_release_assets", HERE / "build_github_release_assets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def make_source_payload(path: Path, entries_order):
    """构造带未引用空洞的旧形态 payload，验证重建时会剔除遗留旧 exe 字节。"""
    data = bytearray()
    metas = []
    for name, content in entries_order:
        offset = len(data)
        data.extend(content)
        metas.append((name, offset, len(content), sha256_bytes(content)))
    # 插入一个未被引用的“旧 eNSP-Clone.exe”空洞，类似历史发布包
    data.extend(b"OLD-DUPLICATE-EXE-" * 4096)
    payload_data_size = len(data)
    lines = ["SIZE\t%d" % payload_data_size]
    for name, offset, size, digest in metas:
        lines.append("FILE\t%s\t%d\t%d\t%s" % (name, offset, size, digest))
    manifest = ("\n".join(lines) + "\n").encode("utf-8")
    with path.open("wb") as f:
        f.write(data)
        f.write(manifest)
        f.write(struct.pack("<Q", len(manifest)))
        f.write(MAGIC)
    return payload_data_size, manifest


def compile_test_setup(repo_root: Path, resource_text: str, out_exe: Path, source_mutator=None):
    work = Path(tempfile.mkdtemp(prefix="ensp-online-test-build-"))
    res = work / "online-manifest.txt"
    res.write_text(resource_text, encoding="utf-8", newline="\n")
    source = repo_root / "installer" / "ensp_setup.cs"
    if source_mutator is not None:
        text = source_mutator(source.read_text(encoding="utf-8"))
        source = work / "ensp_setup_test_variant.cs"
        source.write_text(text, encoding="utf-8", newline="\n")
    cmd = [
        str(CSC), "-nologo", "-target:exe", "-platform:x64", "-optimize+",
        "-out:" + str(out_exe),
        "-resource:%s,eNSP.OnlineReleaseManifest.txt" % res,
        str(source),
    ]
    p = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, encoding="mbcs", errors="replace")
    shutil.rmtree(work, ignore_errors=True)
    if p.returncode != 0:
        raise RuntimeError("csc failed: %s\n%s" % (p.stdout, p.stderr))


class TestServerState:
    def __init__(self, root: Path):
        self.root = root
        self.requests = []
        self.mode = "normal"  # normal | fail500 | drop_once | corrupt_once | etag_change_once | redirect
        self.fail_remaining = 0
        self.drop_done = False
        self.corrupt_done = False
        self.etag_step = 0
        self.redirect_done = False
        self.lock = threading.Lock()


class RangeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: TestServerState = None

    def log_message(self, fmt, *args):
        pass

    def _record(self, extra=None):
        with self.state.lock:
            item = {"path": self.path, "range": self.headers.get("Range"), "if_range": self.headers.get("If-Range")}
            if extra:
                item.update(extra)
            self.state.requests.append(item)

    def do_GET(self):
        st = self.state
        path = self.path.split("?", 1)[0]
        with st.lock:
            mode = st.mode
            fail_remaining = st.fail_remaining
            drop_done = st.drop_done
            corrupt_done = st.corrupt_done
            etag_step = st.etag_step
            redirect_done = st.redirect_done
        self._record()
        if mode == "fail500":
            with st.lock:
                if st.fail_remaining > 0:
                    st.fail_remaining -= 1
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
        if mode == "redirect" and not redirect_done and not path.startswith("/real/"):
            with st.lock:
                st.redirect_done = True
            self.send_response(302)
            self.send_header("Location", "/real/" + path.lstrip("/"))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        rel = path
        if rel.startswith("/real/"):
            rel = rel[len("/real"):]
        file_path = st.root / Path(rel).name
        if not file_path.is_file():
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = file_path.read_bytes()
        if mode == "corrupt_once" and not corrupt_done and "part001" in rel:
            # 首次返回同样长度但翻转一个字节的损坏分卷
            bad = bytearray(data)
            bad[len(bad) // 2] ^= 0x5A
            with st.lock:
                st.corrupt_done = True
            data = bytes(bad)
        etag = '"v1"'
        if mode == "etag_change_once":
            with st.lock:
                st.etag_step += 1
                step = st.etag_step
            if step >= 2:
                etag = '"v2"'
        size = len(data)
        range_hdr = self.headers.get("Range")
        start = 0
        end = size - 1
        status = 200
        if range_hdr and range_hdr.startswith("bytes=") and mode != "etag_change_once_force_full":
            spec = range_hdr[len("bytes="):].split("-", 1)[0]
            start = int(spec)
            if mode == "etag_change_once" and etag == '"v2"':
                # 返回 206 但 ETag 已变，客户端应丢弃旧片段并重下
                pass
            if start >= size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        body = data[start:end + 1]
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        if mode == "drop_once" and not drop_done:
            with st.lock:
                st.drop_done = True
            half = max(1, len(body) // 2)
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(body[:half])
                self.wfile.flush()
            except Exception:
                pass
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            return
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except Exception:
            pass


def start_server(root: Path):
    state = TestServerState(root)
    handler = type("BoundHandler", (RangeHandler,), {"state": state})
    class QuietServer(http.server.ThreadingHTTPServer):
        daemon_threads = True
        def handle_error(self, request, client_address):
            pass
    srv = QuietServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, state


def run_setup(exe: Path, args, timeout=90):
    p = subprocess.run([str(exe)] + args, capture_output=True, timeout=timeout)
    out = p.stdout.decode("utf-8", errors="replace") + p.stderr.decode("utf-8", errors="replace")
    return p.returncode, out


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    builder = load_builder()
    assert CSC.is_file(), "找不到 csc.exe: %s" % CSC
    base_tmp = Path(tempfile.mkdtemp(prefix="ensp-online-test-"))
    failures = []

    def check(name, cond, detail=""):
        if cond:
            print("PASS:", name)
        else:
            print("FAIL:", name, detail)
            failures.append(name)

    try:
        entries_order = [(name, (("ENTRY:" + name + ":").encode() * 3000)[:20000]) for name in builder.CANONICAL_ENTRIES]
        src_payload = base_tmp / "source.dat"
        make_source_payload(src_payload, entries_order)
        parts_dir = base_tmp / "parts"
        parts_dir.mkdir()
        info = builder.build_parts(src_payload, parts_dir, part_size=80_000)
        check("payload rebuilt without orphan gap", info["removed_unreferenced_bytes"] > 0 and len(info["parts"]) >= 3,
              json.dumps(info)[:500])
        for p in info["parts"]:
            check("part under 2GiB: " + p["name"], p["size"] < 2048 * 1024 * 1024)
        srv, st = start_server(parts_dir)
        port = srv.server_address[1]
        base_url = "http://127.0.0.1:%d" % port
        resource = builder.make_embedded_manifest(info, base_url, "1.0.0", "v1.0.0", "CelesteCN/eNSP-Clone")
        # 写入测试工作区的临时清单不会覆盖最终构建清单
        setup_exe = base_tmp / "test-setup.exe"
        compile_test_setup(ROOT, resource, setup_exe)

        rc, out = run_setup(setup_exe, ["--release-info"])
        check("--release-info rc=0", rc == 0 and "PAYLOAD_SIZE=%d" % info["payload_size"] in out, out[:300])

        def fresh_dl(name):
            d = base_tmp / name
            args = ["--install-dir=" + str(d), "--dry-run", "--download-base=" + base_url,
                    "--retry-count=3", "--retry-delay-ms=10"]
            return d, args

        # 1) 正常下载 + 合并 + 逐条目校验
        st.mode = "normal"
        d, args = fresh_dl("normal")
        rc, out = run_setup(setup_exe, args)
        check("normal online download + dry-run passes", rc == 0 and "DRY-RUN OK" in out and "分卷合并与完整 SHA-256 校验通过" in out, out[-1200:])
        check("download-only cache cleaned parts after merge", not list((d / "wsl" / "download-cache").glob("*.part*")))
        merged = d / "wsl" / "download-cache" / "eNSP-Clone-Payload.dat"
        check("merged payload matches expected", merged.is_file() and sha256_bytes(merged.read_bytes()) == info["payload_sha256"])

        # 2) 复用已校验缓存，不再请求网络
        st.requests.clear()
        rc, out = run_setup(setup_exe, args)
        check("verified cache reused without network requests", rc == 0 and len(st.requests) == 0 and "跳过重复下载" in out, out[-600:])

        # 3) 302 重定向
        st.mode = "redirect"; st.redirect_done = False
        d, args = fresh_dl("redirect")
        rc, out = run_setup(setup_exe, args)
        check("302 redirect handled", rc == 0 and "下载地址重定向" in out, out[-800:])

        # 4) 500 重试后成功
        st.mode = "fail500"; st.fail_remaining = 2
        d, args = fresh_dl("fail500")
        rc, out = run_setup(setup_exe, args)
        check("HTTP 500 retries and succeeds", rc == 0 and "分卷失败（第 1/" in out and "DRY-RUN OK" in out, out[-1200:])

        # 5) 连接中断自动续传（同一进程内重试带 Range）
        st.mode = "drop_once"; st.drop_done = False; st.requests.clear()
        d, args = fresh_dl("drop_once")
        rc, out = run_setup(setup_exe, args)
        has_range = any(r["range"] for r in st.requests if "part001" in r["path"])
        check("interrupted connection resumes with Range", rc == 0 and has_range and "继续下载分卷" in out, out[-1200:])

        # 6) 跨进程断点续传：第一次重试次数 1 遇断连失败并保留 .part，第二次继续
        st.mode = "drop_once"; st.drop_done = False; st.requests.clear()
        d, args = fresh_dl("cross_process")
        rc1, out1 = run_setup(setup_exe, ["--install-dir=" + str(d), "--dry-run", "--download-base=" + base_url,
                                         "--retry-count=1", "--retry-delay-ms=10"])
        part = d / "wsl" / "download-cache" / "eNSP-Clone-Payload.part001.part"
        check("failed download keeps partial file", rc1 != 0 and part.is_file() and part.stat().st_size > 0, out1[-1000:])
        st.mode = "normal"; st.requests.clear()
        rc2, out2 = run_setup(setup_exe, ["--install-dir=" + str(d), "--dry-run", "--download-base=" + base_url,
                                         "--retry-count=2", "--retry-delay-ms=10"])
        resumed = any((r["range"] or "").startswith("bytes=") for r in st.requests if "part001" in r["path"])
        check("new process resumes existing .part", rc2 == 0 and resumed and "继续下载分卷" in out2, out2[-1200:])

        # 7) 分卷损坏：SHA-256 不匹配后重下
        st.mode = "corrupt_once"; st.corrupt_done = False; st.requests.clear()
        d, args = fresh_dl("corrupt")
        rc, out = run_setup(setup_exe, args)
        check("corrupted part rejected and re-downloaded", rc == 0 and "SHA-256 不匹配" in out and "DRY-RUN OK" in out, out[-1500:])

        # 8) ETag 变化：旧片段丢弃后从头下载
        st.mode = "etag_change_once"; st.etag_step = 0; st.requests.clear()
        d, args = fresh_dl("etag")
        # 先制造一次中断并保留 .part，再注入 ETag 变化需要两阶段
        st.mode = "drop_once"; st.drop_done = False
        rc1, out1 = run_setup(setup_exe, ["--install-dir=" + str(d), "--dry-run", "--download-base=" + base_url,
                                         "--retry-count=1", "--retry-delay-ms=10"])
        st.mode = "etag_change_once"; st.etag_step = 1; st.requests.clear()
        rc2, out2 = run_setup(setup_exe, ["--install-dir=" + str(d), "--dry-run", "--download-base=" + base_url,
                                         "--retry-count=3", "--retry-delay-ms=10"])
        check("ETag change restarts from zero", rc2 == 0 and "ETag 已变化" in out2, (out1[-300:] + "\n" + out2[-1500:]))

        # 9) 404 立即报错，不无限重试
        missing_name = info["parts"][0]["name"]
        moved = parts_dir / (missing_name + ".hidden")
        (parts_dir / missing_name).rename(moved)
        st.mode = "normal"
        d, args = fresh_dl("notfound")
        rc, out = run_setup(setup_exe, ["--install-dir=" + str(d), "--dry-run", "--download-base=" + base_url,
                                       "--retry-count=5", "--retry-delay-ms=10"])
        (moved).rename(parts_dir / missing_name)
        check("HTTP 404 fails fast with diagnostic", rc == 1 and "E-DOWNLOAD-HTTP" in out and "HTTP 404" in out, out[-1200:])

        # 10) 磁盘空间不足在下载前报 E-DISK-SPACE
        fake_parts = []
        for i in range(1, 101):
            fake_parts.append({"name": "fake.part%03d" % i, "size": 1900 * 1024 * 1024,
                               "sha256": "0" * 64})
        fake_manifest = {
            "payload_name": "eNSP-Clone-Payload.dat",
            "payload_size": sum(p["size"] for p in fake_parts),
            "payload_sha256": "1" * 64,
            "parts": fake_parts,
        }
        fake_resource = builder.make_embedded_manifest(fake_manifest, "https://example.invalid", "1.0.0", "v1.0.0", "CelesteCN/eNSP-Clone")
        fake_exe = base_tmp / "test-huge-setup.exe"
        compile_test_setup(ROOT, fake_resource, fake_exe)
        d, _ = fresh_dl("disk")
        rc, out = run_setup(fake_exe, ["--install-dir=" + str(d), "--dry-run", "--download-base=https://example.invalid",
                                      "--retry-count=1", "--retry-delay-ms=10"])
        check("insufficient disk fails before network with E-DISK-SPACE", rc == 1 and "E-DISK-SPACE" in out and "磁盘空间" in out, out[-1200:])

        # 11) 离线附属 Payload 优先（不访问网络）
        d, _ = fresh_dl("offline")
        d.mkdir(parents=True, exist_ok=True)
        # 构造带内嵌/同目录 payload 的 exe：直接复制在线 setup 并放置同目录 payload
        offline_dir = base_tmp / "offline-package"
        offline_dir.mkdir()
        offline_setup = offline_dir / "eNSP-Clone-Setup.exe"
        shutil.copyfile(setup_exe, offline_setup)
        # 用干净重建合并后的 payload 文件作为离线 payload
        shutil.copyfile(merged, offline_dir / "eNSP-Clone-Payload.dat")
        st.requests.clear()
        st.mode = "normal"
        rc, out = run_setup(offline_setup, ["--install-dir=" + str(d), "--dry-run", "--no-images"])
        check("sibling offline payload preferred without network", rc == 0 and len(st.requests) == 0 and "同目录离线 payload" in out, out[-1000:])

        # 12) 非安全远端 HTTP 被拒绝
        d, _ = fresh_dl("insecure")
        rc, out = run_setup(setup_exe, ["--install-dir=" + str(d), "--dry-run", "--download-base=http://example.com"])
        check("non-loopback HTTP rejected", rc == 1 and "E-DOWNLOAD-URL" in out and "只允许从 HTTPS 下载" in out, out[-800:])

        # 13) 40/41 等非约定退出码必须被顶层捕获并归一化，不得原样透传
        def inject_rc_marker(text):
            needle = "        static int RunMain(string[] args)\n        {"
            replacement = (needle +
                           "\n            if (args.Length == 1 && args[0] == \"--test-return-40\") return 40;" +
                           "\n            if (args.Length == 1 && args[0] == \"--test-return-41\") return 41;")
            assert needle in text
            return text.replace(needle, replacement, 1)
        rc_test_exe = base_tmp / "test-return-code-setup.exe"
        compile_test_setup(ROOT, resource, rc_test_exe, source_mutator=inject_rc_marker)
        for raw_rc in (40, 41):
            rc, out = run_setup(rc_test_exe, ["--test-return-%d" % raw_rc])
            check("raw exit code %d normalized with diagnostic" % raw_rc,
                  rc == 1 and ("E-CHILD-EXIT-%d" % raw_rc) in out and ("raw_exit_code=%d" % raw_rc) in out,
                  out[-800:])

        # 14) 未知参数返回结构化诊断
        rc, out = run_setup(setup_exe, ["--not-a-real-option"])
        check("unknown argument handled with E-ARGUMENT", rc == 1 and "E-ARGUMENT" in out and "未知安装参数" in out, out[-600:])

    finally:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
        shutil.rmtree(base_tmp, ignore_errors=True)

    if failures:
        print("\nRESULT: FAILED %d test(s): %s" % (len(failures), ", ".join(failures)))
        return 1
    print("\nRESULT: ALL ONLINE INSTALLER TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
