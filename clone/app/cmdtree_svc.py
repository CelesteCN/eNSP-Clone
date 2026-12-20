# -*- coding: utf-8 -*-
"""VRP 命令树接线层。

给没有固件镜像的设备（交换机 / AC / AP / USG）一套真机同款命令树：

  * `?` 按视图列出完整命令清单（不再是手写的十来条）
  * Tab 补全、唯一前缀缩写、`^` 定位错误
  * 已经写好的命令实现一行不删：改名成 ``cmd_xxx`` 挂到树上，入口先问树；
    树命中就执行 handler（handler 再调回原来的视图分发器），没挂 handler 的
    命令明确说「已识别、未模拟」
  * AP / USG 以前完全没有命令行，现在整条链路交给命令树（SoftCLI）

命令树包在 ``<项目>/vrp_cmdtree``，由 ``tools/build_trees.py`` 编译；
型号映射见 ``vrp_cmdtree/cmdtree/models.json``。
"""

from __future__ import annotations

import os
import sys
import threading
import time

from pathlib import Path

from . import cli_help_ab
from .cli_view_state import ViewState
from .cli_help_tree import HELP_STORE
from .handler_registry import HandlerRegistry
from vrp_cmdtree.status import apply_status, counts as status_counts
from .cli_candidates import build_candidates
from .cli_position import FixedViewProvider, PositionResolver
from .cli_providers import default_registry
from .profiles import (apply_capabilities, disabled_capability,
                       profile_for_model, registry as profile_registry)

# 后端在 WSL 里通过 /opt/ensp-clone/app 这个软链接跑，__file__ 是软链接路径；
# resolve() 回到仓库的 clone 目录，命令树目录才找得到。
_ROOT = str(Path(__file__).resolve().parent.parent)
_TREE_DIR = os.path.join(_ROOT, "vrp_cmdtree")
if _TREE_DIR not in sys.path:
    sys.path.insert(0, _TREE_DIR)

try:
    from vrp_cmdtree.bridge import DeviceCLI
    from vrp_cmdtree.loader import TreeStore

    STORE = TreeStore(os.path.join(_TREE_DIR, "cmdtree"), max_cached=4)
    _IMPORT_ERROR = ""
except Exception as _e:            # 命令树没编译 / 目录缺失：整层静默降级
    DeviceCLI = None
    STORE = None
    _IMPORT_ERROR = str(_e)

_LOCK = threading.RLock()

_STATUS_ENTRIES = None
_COMMON_BLOCKS = None


def _common_blocks():
    """读取 [common] 块（与 help 树同一份 common.json），用于执行树合并。"""
    global _COMMON_BLOCKS
    if _COMMON_BLOCKS is not None:
        return _COMMON_BLOCKS
    blocks = []
    try:
        from vrp_cmdtree.scope import CommonBlock
        if HELP_STORE is not None and getattr(HELP_STORE, "blocks", None):
            blocks = list(HELP_STORE.blocks)
        else:
            import json
            cp = os.path.join(_TREE_DIR, "cmdtree_help", "common.json")
            if os.path.exists(cp):
                raw = json.loads(Path(cp).read_text(encoding="utf-8"))
                blocks = [CommonBlock.from_dict(x) for x in raw]
    except Exception:
        blocks = []
    _COMMON_BLOCKS = blocks
    return blocks


def _status_entries():
    """执行树使用的状态声明，与 help 树同源（cmdtree_help/status.json）。"""
    global _STATUS_ENTRIES
    if _STATUS_ENTRIES is not None:
        return _STATUS_ENTRIES
    entries = []
    try:
        if HELP_STORE is not None and getattr(HELP_STORE, "status_entries", None):
            entries = HELP_STORE.status_entries
        else:
            import json
            sp = os.path.join(_TREE_DIR, "cmdtree_help", "status.json")
            if os.path.exists(sp):
                from vrp_cmdtree.status import StatusEntry
                raw = json.loads(Path(sp).read_text(encoding="utf-8"))
                entries = [StatusEntry.from_dict(x) for x in raw]
    except Exception:
        entries = []
    _STATUS_ENTRIES = entries
    return entries

# 货架图标 / 设备类型 -> 命令树型号（也能直接给型号，models.json 里有精确表）
ICON_MODEL = {
    "ce": "CE6800",
    "s": "S5700",
    "ne": "NE40E",
    "ar": "AR6700",
    "ap": "AirEngine 9700",
    "ac": "AC6605",
    "usg": "USG6000F-E",
    "cloud": "CLOUD",
    "pc_client": "PC-CLIENT",
    "pc_server": "PC-SERVER",
    "pc_dual": "PC-DUAL",
    "sta": "STA",
}

TYPE_MODEL = {
    "switch": "S5700",
    "router": "NE40E",
    "ac": "AC6605",
    "ap": "AirEngine 9700",
    "usg": "USG6000F-E",
    "pc": "PC-CLIENT",
    "sta": "STA",
    "cloud": "CLOUD",
}

# Phase 5：旧引擎视图 -> help 树视图的补充映射。
# help 树视图补充映射（旧回滚模式已删除，M8 起统一走 help 树）。
HELP_VIEWS = {
    "AC6605": {
        "ssid-prof": "ssid-prof",
        "vap-prof": "vap-prof",
        "reg-prof": "reg-prof",
    },
}


def model_for(dev: dict) -> str:
    """设备 -> 命令树型号。优先货架图标（CE/S/NE/AR...），其次型号字段。"""
    icon = str(dev.get("icon") or "").lower()
    if icon in ICON_MODEL:
        return ICON_MODEL[icon]
    model = str(dev.get("model") or "").strip()
    if model:
        return model
    return TYPE_MODEL.get(str(dev.get("type") or "").lower(), "")


def no_cli(model: str) -> bool:
    """CLOUD 这类虚拟网段设备没有命令行。"""
    if STORE is None or not model:
        return False
    try:
        return STORE.is_no_cli(model)
    except Exception:
        return False


class TreeView:
    """一台设备的命令树 + 当前视图同步。

    ``sync(view_key)`` 只改「用哪棵视图的树」，不碰宿主的 prompt：
    真正的视图状态仍由旧引擎（SwitchCLI/AcCLI）或命令树自己管。
    """

    def __init__(self, model: str, sysname: str = "", store=None, profile=None):
        self.model = model or ""
        self.store = store or STORE
        self.error = ""
        self.cli = None
        self.profile = profile if profile is not None else profile_for_model(self.model)
        self.capability_trimmed = []
        if not self.model:
            self.error = "没有型号"
            return
        if DeviceCLI is None:
            self.error = _IMPORT_ERROR or "命令树没编译"
            return
        try:
            with _LOCK:
                self.cli = DeviceCLI(self.store, model=self.model, sysname=sysname)
                if self.cli.has_cli:
                    # M8：执行树合并 [common] 静态命令（quit/return/display this...），
                    # 与 help 树共用 common.json，避免旧分发器兜底。
                    if not hasattr(self.store, "blocks") and _common_blocks():
                        try:
                            from vrp_cmdtree.scope import merge_common
                            merge_common(self.cli.tree, _common_blocks(), self.model,
                                         self.cli.family or "")
                        except Exception:
                            pass
                    if self.profile is not None:
                        self.capability_trimmed = apply_capabilities(
                            self.cli.tree, self.profile)
                    apply_status(self.cli.tree, _status_entries(), self.model)
        except Exception as e:      # 树文件坏了也不要让控制台打不开
            self.error = str(e)
            self.cli = None

    # ---------- 状态 ----------
    @property
    def ok(self) -> bool:
        return bool(self.cli is not None and self.cli.has_cli)

    def bind(self, obj) -> int:
        """把 obj 上的 cmd_xxx 方法挂成 handler（不改、不删原实现）。"""
        if not self.ok:
            return 0
        try:
            return self.cli.bind_methods(obj)
        except Exception:
            return 0

    def sync(self, view_key: str) -> None:
        if not self.ok or not view_key:
            return
        dev = self.cli.device
        if view_key != dev.view_key:
            dev.view_key = view_key
            dev.stack = [view_key]

    # ---------- ? / 补全 ----------
    def help_rows(self, buf: str):
        """当前输入位置的候选 [(词, 说明)]；树不认识这个位置时返回 None。"""
        if not self.ok:
            return None
        try:
            text = self.cli.device.help(buf)
        except Exception:
            return None
        if not text or text.startswith("Error:"):
            return None
        rows = []
        for line in text.splitlines():
            s = line.strip()
            if not s or s == "<cr>":
                continue
            parts = s.split(None, 1)
            rows.append((parts[0], parts[1].strip() if len(parts) > 1 else ""))
        return rows

    def complete(self, buf: str, pos: int):
        if not self.ok:
            return None
        try:
            words = self.cli.device.suggest(buf[:pos])
        except Exception:
            return None
        # 参数位 <1-4094> 只是提示，Tab 不把它当命令补进去
        return [w for w in (words or []) if not w.startswith("<")]

    # ---------- 执行 ----------
    def denied_capability(self, line: str):
        """Profile 禁用能力的命令返回能力名，供帮助/执行统一拒绝。"""
        if self.profile is None:
            return None
        return disabled_capability(self.profile, line)

    def _capability_error(self, cap: str) -> str:
        pid = getattr(self.profile, "profile_id", "unknown")
        return ("Error: FEATURE_UNSUPPORTED: capability '%s' is disabled on "
                "profile '%s'." % (cap, pid))

    def resolve(self, line: str):
        """解析一行命令，返回 (node, path, tokens)；树不认识就 None。"""
        if not self.ok:
            return None
        toks = (line or "").strip().split()
        if not toks:
            return None
        try:
            node, err, path = self.cli.device._walk(toks)
        except Exception:
            return None
        if err or node is None:
            return None
        return node, path, toks

    def resolve_dispatch(self, line: str):
        """执行解析：先按当前视图严格解析；再允许已实现命令带额外参数
        （如 display interface GE1/0/7）与通用 display 跨视图查找。"""
        hit = self.resolve(line)
        if hit is not None:
            return hit
        if not self.ok:
            return None
        toks = (line or "").strip().split()
        if len(toks) < 2:
            return None
        dev = self.cli.device
        # 1) 最长已解析前缀 + 剩余参数，且该节点必须有可用 handler
        for n in range(len(toks) - 1, 0, -1):
            pre = " ".join(toks[:n])
            h = self.resolve(pre)
            if h is None:
                continue
            node, path, _ = h
            if (node.status in ("implemented", "partial")
                    and dev._lookup_handler(path, node) is not None):
                return node, path, toks
            break
        # 2) 通用 display 命令在其他视图定义时允许执行（VRP 显示命令任意视图可用）
        if toks[0].lower().startswith(("dis", "disp")):
            saved = dev.view_key
            try:
                for key, view in dev.tree.views.items():
                    if key == saved:
                        continue
                    if not any(n.startswith("display") for n in view.nodes):
                        continue
                    dev.view_key = key
                    h = self.resolve(line)
                    if h is not None:
                        node, path, _ = h
                        if (node.status in ("implemented", "partial")
                                and dev._lookup_handler(path, node) is not None):
                            return h
            finally:
                dev.view_key = saved
        return None

    def run(self, line: str):
        """树接住这行命令时返回要打印的文本；树不认识返回 None（交回旧引擎）。"""
        if not (line or "").rstrip().endswith("?"):
            cap = self.denied_capability(line)
            if cap:
                return self._capability_error(cap)
        hit = self.resolve(line)
        if hit is None:
            return None
        node, path, toks = hit
        cmd = " ".join(toks)
        if node.status == "unsupported":
            return ("Error: FEATURE_UNSUPPORTED: command '%s' is not "
                    "supported on this model." % cmd)
        if node.status == "syntax-only":
            if (node.children and not node.slots
                    and not getattr(node, "allow_end", False)):
                return ("Error: Incomplete command found at '^' position.\n"
                        + cmd + "\n" + " " * len(cmd) + "^")
            return ("Error: NOT_IMPLEMENTED: command '%s' is recognized "
                    "but not implemented in this clone." % cmd)
        dev = self.cli.device
        fn = dev._lookup_handler(path, node)
        if fn is not None:
            try:
                out = fn(dev, node, dev.canonical_tokens(toks))
            except Exception as e:
                return f"Error: {e}"
            return out or ""
        if node.status == "unsupported":
            return ("Error: FEATURE_UNSUPPORTED: command '%s' is not "
                    "supported on this model." % cmd)
        cmd = " ".join(toks)
        if node.enter:
            return (f"Info: {cmd} 会进入 {node.enter} 视图；"
                    "本克隆版没有模拟这个视图，配置不会生效。")
        if node.children and not node.slots and not getattr(node, "allow_end", False):
            # 只有子命令、没有参数位的节点（如 display），单独回车是不完整命令
            return ("Error: Incomplete command found at '^' position.\n"
                    + cmd + "\n" + " " * len(cmd) + "^")
        return ("Error: NOT_IMPLEMENTED: command '%s' is recognized "
                "but not implemented in this clone." % cmd)

    def execute(self, line: str) -> str:
        """整行交给命令树（SoftCLI 用，没有旧引擎兜底）。"""
        if not self.ok:
            return ""
        if not (line or "").rstrip().endswith("?"):
            cap = self.denied_capability(line)
            if cap:
                return self._capability_error(cap)
        hit = self.resolve(line)
        text = self.cli.execute(line)
        if hit is not None:
            node = hit[0]
            if (node.children and not node.slots
                    and not getattr(node, "allow_end", False)
                    and text.startswith("Info:")):
                cmd = " ".join((line or "").split())
                return ("Error: Incomplete command found at '^' position.\n"
                        + cmd + "\n" + " " * len(cmd) + "^")
        return text

    def stats(self) -> dict:
        return {
            "model": self.model,
            "family": getattr(self.cli, "family", None) if self.ok else None,
            "profile_id": getattr(self.profile, "profile_id", None),
            "capability_trimmed": list(self.capability_trimmed),
            "ok": self.ok,
            "error": self.error,
        }


class TreeMixin:
    """给「旧引擎 + 命令树」的设备 CLI 用（SwitchCLI / AcCLI）。

    宿主类需要：``self.out``、``self._p``、``self._help_list``、
    ``self.view``、``TREE_VIEWS``。
    """

    TREE_VIEWS = {}
    tree = None
    tree_model = ""

    # ---------- 接线 ----------
    def attach_tree(self, model: str) -> None:
        self.tree_model = model or ""
        self.handlers = HandlerRegistry()
        if not self.tree_model or no_cli(self.tree_model):
            self.tree = None
            return
        self.tree = TreeView(self.tree_model, getattr(self, "sysname", "") or "")
        if self.tree.ok:
            self.handlers.bind_methods(self)
            # 带连字符的命令路径（system-view / router-id / ap-group ...）
            # bind_methods 会把 cmd_xxx 的下划线换成空格，对不上，显式再挂一次
            for path, name in (getattr(self, "TREE_ALIASES", None) or {}).items():
                if callable(getattr(self, name, None)):
                    self.handlers.register_path(path, name)
            # 执行查找统一走注册表：DeviceCLI / VrpDevice 看到的就是它
            self.tree.cli.device.handlers = self.handlers
            key = self.tree_view_key()
            if key:
                self.tree.sync(key)

    def profile_denied(self, line: str):
        """当前命令是否命中 Profile 禁用的能力；命中返回能力名。"""
        tree = getattr(self, "tree", None)
        if tree is None or not getattr(tree, "ok", False):
            return None
        return tree.denied_capability(line)

    def add_profile_denied(self, line: str) -> bool:
        """执行入口的统一拒绝：Profile 禁用的能力不得回退旧分发器执行。"""
        cap = self.profile_denied(line)
        if not cap:
            return False
        tree = getattr(self, "tree", None)
        pid = getattr(getattr(tree, "profile", None), "profile_id", "unknown")
        self._p("Error: FEATURE_UNSUPPORTED: capability '%s' is disabled on "
                "profile '%s'." % (cap, pid))
        return True

    # ---------- M7：粗粒度角色与等级授权（§3.5） ----------
    auth_role = "network-admin"
    auth_privilege = 15

    def set_auth(self, role: str, privilege=None) -> None:
        """设置当前会话角色/等级；未知角色直接拒绝。"""
        tree = getattr(self, "tree", None)
        prof = getattr(tree, "profile", None) if tree is not None else None
        spec = None
        if prof is not None:
            spec = (prof.roles or {}).get(role)
        if spec is None:
            raise ValueError("PERMISSION_DENIED: unknown role '%s'." % role)
        level = int(spec.get("level", 15))
        self.auth_role = role
        self.auth_privilege = level if privilege is None else int(privilege)

    def _is_restricted(self) -> bool:
        return not (getattr(self, "auth_role", "network-admin") == "network-admin"
                    and int(getattr(self, "auth_privilege", 15)) >= 15)

    def _candidate_denied(self, base: str, word: str) -> bool:
        """按同一角色定义裁剪候选：? 与 Tab 都走这里。"""
        if not self._is_restricted() or not word or word == "<cr>":
            return False
        line = (base + word).strip()
        return bool(self.auth_error(line))

    def _command_family(self, first: str) -> str:
        tree = getattr(self, "tree", None)
        prof = getattr(tree, "profile", None) if tree is not None else None
        if first in ("display", "ping", "tracert", "terminal", "reset", "save"):
            return "diagnostics"
        if first in ("system-view", "sys", "quit", "return", "exit"):
            return "navigation"
        fams = list(getattr(prof, "command_families", []) or [])
        if first in fams:
            return first
        return "config"

    def auth_error(self, line: str):
        """返回权限不足错误文本；管理员默认路径不增加开销。"""
        role = getattr(self, "auth_role", "network-admin")
        priv = int(getattr(self, "auth_privilege", 15))
        tree = getattr(self, "tree", None)
        prof = getattr(tree, "profile", None) if tree is not None else None
        if prof is None:
            return None
        reg = profile_registry()
        if role == "network-admin" and priv >= 15:
            return None
        toks = (line or "").strip().split()
        if not toks:
            return None
        first = toks[0].lower()
        cli_view = getattr(self, "view", "user") or "user"
        if first in ("system-view", "sys"):
            return reg.authorize(prof, role, priv, view="system")
        if first in ("quit", "return", "exit"):
            return reg.authorize(prof, role, priv, view="user")
        family = self._command_family(first)
        err = reg.authorize(prof, role, priv, command_family=family,
                            view=cli_view)
        return err

    def add_auth_denied(self, line: str) -> bool:
        if (line or "").rstrip().endswith("?"):
            return False
        err = self.auth_error(line)
        if not err:
            return False
        self._p(err)
        return True

    # ---------- M3：视图状态（唯一状态源） ----------
    # 视图的父链；子类可以覆盖。缺少的视图默认挂到 system 下。
    VIEW_PARENTS = {
        "system": "user",
        "iface": "system",
        "vlanif": "system",
        "mgmt": "system",
        "loopback": "system",
        "vlan": "system",
        "ospf": "system",
        "ospf-area": "ospf",
        "wlan": "system",
        "ap": "wlan",
        "ap-group": "wlan",
        "ap-group-radio": "ap-group",
        "sec-prof": "wlan",
        "ssid-prof": "wlan",
        "vap-prof": "wlan",
        "reg-prof": "wlan",
        "ip-pool": "wlan",
    }

    @property
    def view(self) -> str:
        """只读别名；唯一状态在 ``view_state.cli_view``。"""
        state = getattr(self, "view_state", None)
        if state is None:
            raise AttributeError("view")
        return state.cli_view

    @view.setter
    def view(self, _value: str) -> None:
        raise AttributeError("view 只读；请用 set_view()/quit_view()")

    def set_view(self, view: str) -> None:
        """切换 CLI 视图，按父链重建视图栈，并同步命令树。"""
        mapping = dict(self.TREE_VIEWS or {})
        if not hasattr(self, "view_state"):
            self.view_state = ViewState(view, mapping.get(view, ""), mapping)
        self.view_state.mapping = mapping
        self.view_state.renderer = getattr(self, "_render_prompt", None)
        self.view_state.enter(view, self.VIEW_PARENTS)
        self._sync_view_tree()
        self._assert_view_sync()

    def quit_view(self) -> str:
        """``quit`` 的统一步骤：弹到父视图并同步命令树。"""
        if not hasattr(self, "view_state"):
            return getattr(self, "view", "user")
        view = self.view_state.leave()
        self._sync_view_tree()
        self._assert_view_sync()
        return view

    def _sync_view_tree(self) -> None:
        key = self.view_state.tree_view
        tree = getattr(self, "tree", None)
        if key and tree is not None and tree.ok:
            tree.sync(key)

    def _assert_view_sync(self) -> None:
        if not __debug__ or getattr(self, "svc_mode", ""):
            return
        state = getattr(self, "view_state", None)
        if state is None:
            return
        if state.cli_view != getattr(self, "view", ""):
            raise AssertionError(
                f"ViewState cli_view={state.cli_view!r} != self.view="
                f"{getattr(self, 'view', '')!r}")
        if state.stack and state.stack[-1] != state.cli_view:
            raise AssertionError(
                f"ViewState stack={state.stack!r} 与 cli_view="
                f"{state.cli_view!r} 不一致")
        expected = state.expected_tree()
        if state.tree_view != expected:
            raise AssertionError(
                f"ViewState tree_view={state.tree_view!r} != expected "
                f"{expected!r} for {state.cli_view!r}")
        tree = getattr(self, "tree", None)
        if expected and tree is not None and tree.ok:
            actual = tree.cli.device.view_key
            if actual != expected:
                raise AssertionError(
                    f"tree view_key={actual!r} != expected {expected!r} "
                    f"for CLI view {state.cli_view!r}")

    def tree_primary(self, line: str) -> bool:
        """命令树认识且挂了 cmd_xxx handler：由 handler 执行，旧实现不变。"""
        if self.tree is None or not self.tree.ok:
            return False
        key = self.tree_view_key()
        if not key:
            return False
        self.tree.sync(key)
        hit = self.tree.resolve_dispatch(line)
        if hit is None:
            return False
        node, path, toks = hit
        cmd = " ".join(toks)
        if node.status == "unsupported":
            self._p(f"Error: FEATURE_UNSUPPORTED: command '{cmd}' is not "
                    "supported on this model.")
            return True
        if node.status == "syntax-only":
            if (node.children and not node.slots
                    and not getattr(node, "allow_end", False)):
                self._p("Error: Incomplete command found at '^' position.")
                self._p(cmd)
                self._p(" " * len(cmd) + "^")
            else:
                self._p(f"Error: NOT_IMPLEMENTED: command '{cmd}' is recognized "
                        "but not implemented in this clone.")
            return True
        fn = self.tree.cli.device._lookup_handler(path, node)
        if fn is None:
            return False
        mark = len(self.out)
        try:
            out = fn(self.tree.cli.device, node,
                     self.tree.cli.device.canonical_tokens(toks))
        except Exception as e:
            self._p(f"Error: {e}")
            return True
        if isinstance(out, str) and out:
            for row in out.splitlines():
                self._p(row)
        # 命中的是上层兜底 handler（例如 display），旧实现其实不认识这条子命令：
        # 用命令树的口径回答，别把 Unrecognized 当最终结果
        if "Unrecognized command" in "".join(self.out[mark:]):
            del self.out[mark:]
            cmd = " ".join(toks)
            if node.enter:
                self._p(f"Info: {cmd} 会进入 {node.enter} 视图；"
                        "本克隆版没有模拟这个视图，配置不会生效。")
            elif node.status == "unsupported":
                self._p(f"Error: FEATURE_UNSUPPORTED: command '{cmd}' is not "
                        "supported on this model.")
            else:
                self._p(f"Error: NOT_IMPLEMENTED: command '{cmd}' is recognized "
                        "but not implemented in this clone.")
        return True

    def tree_view_key(self):
        """旧引擎的视图 -> 命令树视图 key；对不上返回 None（只用手写帮助）。"""
        mode = getattr(self, "svc_mode", "")
        if mode:
            return {"aaa": "aaa", "vty": "user-interface-vty"}.get(mode)
        state = getattr(self, "view_state", None)
        if state is not None and state.cli_view == getattr(self, "view", ""):
            return state.tree_view or None
        return (self.TREE_VIEWS or {}).get(getattr(self, "view", ""), None)

    # ---------- ? / 补全 ----------
    # ---------- Phase 2：help profile（只读，执行树不动） ----------
    def _candidate_tree(self):
        """新模式优先用 help 树；没有编译时退回执行树。"""
        if getattr(self, "help_tree", None) is not None:
            return self.help_tree if self.help_tree.ok else self.tree
        self.help_tree = None
        if HELP_STORE is not None and self.tree is not None and self.tree.ok:
            try:
                ht = TreeView(self.tree.model, self.tree.cli.sysname,
                              store=HELP_STORE,
                              profile=getattr(self, "profile", None))
                if ht.ok:
                    self.help_tree = ht
            except Exception:
                self.help_tree = None
        return self.help_tree if self.help_tree is not None else self.tree

    def help_view_key(self):
        """帮助树用的视图 key：先查旧映射，再查只给新路径的补充映射。"""
        key = self.tree_view_key()
        if key:
            return key
        extra = HELP_VIEWS.get(getattr(self, "tree_model", ""), {}) or {}
        return extra.get(getattr(self, "view", ""), None)

    def _position(self, buf, pos):
        tree = self._candidate_tree()
        if tree is None or not tree.ok:
            return None
        key = self.help_view_key()
        if not key:
            return None
        tree.sync(key)
        key2, view = tree.cli.device.resolve_view(key)
        if view is None:
            return None
        return PositionResolver(FixedViewProvider(view)).resolve(
            buf, pos, key2 or key)

    def _new_candidates(self, buf, pos, mode):
        position = self._position(buf, pos)
        if position is None:
            return None
        registry = getattr(self, "candidate_registry", None) or default_registry()
        res = build_candidates(position, self, mode, registry,
                               cli_help_ab.show_values())
        if self._is_restricted():
            start, cands = res
            base = (buf or "")[:start]
            cands = [c for c in cands
                     if not self._candidate_denied(base, c.word)]
            res = (start, cands)
        return res

    def help_with_tree(self, buf="", pos=None) -> None:
        """帮助列表：静态命令只来自 help 树（M8 起旧表与旧模式已删除）。"""
        pos = len(buf) if pos is None else pos
        res = self._new_candidates(buf, pos, "help")
        if res is None:
            self._help_list([], "", buf, pos)
            return
        _, cands = res
        self._help_list([(c.word, c.help) for c in cands], "", buf, pos)

    def complete_with_tree(self, buf, pos):
        """Tab 补全：只走 help 树；没有候选时返回空列表。"""
        res = self._new_candidates(buf, pos, "tab")
        if res is None:
            start = buf.rfind(" ", 0, pos) + 1
            return start, []
        return res[0], [(c.word, c.help) for c in res[1]]

    # ---------- 树里新补的 display 命令（cmd_xxx -> handler） ----------
    def cmd_display_clock(self):
        t = time.localtime()
        return (time.strftime("%Y-%m-%d %H:%M:%S", t) + "\r\n"
                + time.strftime("%A", t) + "\r\n"
                + "Time Zone(China-Standard-Time) : UTC+08:00")

    def cmd_display_users(self):
        user = "admin"
        try:
            svc = self.cfg.svc or {}
            user = next(iter(svc.get("users") or {}), user)
        except Exception:
            pass
        return ("  UserIndex    Line      UserName        HostName"
                "        LoginTime\r\n"
                f"  0            con 0     {user:<16}127.0.0.1       "
                + time.strftime("%Y-%m-%d %H:%M:%S"))

    def cmd_display_device(self):
        model = self.tree_model or "HUAWEI"
        state = "Normal"
        return ("Device status:\r\n"
                "Slot  Type                    Online    Power    Status\r\n"
                f"1     {model:<24}Present   PowerOn  {state}")


class SoftCLI(TreeMixin):
    """没有固件镜像的设备（AP / USG）的命令行：整条链路交给命令树。

    AP / USG 在克隆版里只做二层转发，以前点「命令行」只有一句提示。
    现在命令树就是它们的 CLI：``?``、缩写、视图跳转、错误定位都能用，
    真正有行为的命令由 ``cmd_xxx`` handler 提供，其余明确回「未模拟」。
    """

    def __init__(self, dev: dict, model: str, on_change=None, history=None,
                 running=True, ports=None, banner=""):
        self.dev = dev or {}
        self.dev_name = self.dev.get("name") or model or "DUT"
        self.model = model or self.dev_name
        self.on_change = on_change
        self.running = bool(running)
        self.ports = list(ports or [])
        self.banner = banner or ""
        self.out = []
        self.sysname = self.dev_name
        self.tree = None
        self.attach_tree(model)
        if self.tree is not None and self.tree.ok:
            dev_obj = self.tree.cli.device
            dev_obj.sysname = self.sysname
            dev_obj.prompt = dev_obj._render_prompt(dev_obj.view_key)
            # 带连字符的命令路径：register 显式挂
            self.tree.cli.register("display current-configuration",
                                   self.cmd_display_current_configuration)
        from .cli_line import LineEditor
        self.editor = LineEditor(self.prompt, self.execute, self.help,
                                 self.complete, self.out, history)

    # ---------- 输出 ----------
    def prompt(self) -> str:
        if self.tree is not None and self.tree.ok:
            return self.tree.cli.prompt
        return f"<{self.sysname}>"

    def _p(self, text=""):
        self.out.append(text + "\r\n")

    def feed(self, data: str) -> str:
        return self.editor.feed(data)

    def available(self) -> bool:
        return bool(self.tree is not None and self.tree.ok)

    # ---------- 输入 ----------
    def execute(self, line):
        text = ""
        if self.available() and not self.add_auth_denied(line):
            text = self.tree.execute(line)
        elif not line.strip():
            return
        else:
            text = (f"Info: {self.model} 的命令树没有加载（{self.tree.error}），"
                    "先在后端跑一次 vrp_cmdtree/tools/build_trees.py。")
        if text:
            for row in text.splitlines():
                self._p(row)

    # ---------- ? / 补全 ----------
    def help_view_key(self):
        """AP/USG 的视图 key 由执行树维护，help 树用同一个 key。"""
        if self.tree is None or not self.tree.ok:
            return None
        return self.tree.cli.device.view_key

    def _help_source(self):
        """静态帮助只读 help 树；help 树缺失时才退回执行树。"""
        tree = self._candidate_tree()
        if tree is None or not tree.ok:
            return self.tree
        key = self.help_view_key()
        if key:
            tree.sync(key)
        return tree

    def help(self, buf="", pos=None):
        pos = len(buf) if pos is None else pos
        self.out.append("?")
        self._p("")
        text = ""
        if self.available():
            tree = self._help_source()
            text = tree.execute(buf.rstrip() + "?")
        if text and self._is_restricted():
            kept = []
            base = (buf.rstrip() + " ") if buf.strip() else ""
            for row in text.splitlines():
                s = row.strip()
                tok = s.split()[0] if s else ""
                if tok and tok != "<cr>" and not tok.startswith("<") \
                        and self._candidate_denied(base, tok):
                    continue
                kept.append(row)
            text = "\n".join(kept)
        if text:
            for row in text.splitlines():
                self._p(row)
        self.out.append(self.prompt() + " " + buf)
        back = len(buf) - pos
        if back > 0:
            self.out.append(f"\x1b[{back}D")

    def complete(self, buf, pos):
        start = buf.rfind(" ", 0, pos) + 1
        if not self.available():
            return start, []
        tree = self._help_source()
        words = tree.complete(buf, pos) or []
        if self._is_restricted():
            base = (buf or "")[:start]
            words = [w for w in words if not self._candidate_denied(base, w)]
        desc = {w.lower(): d for w, d in (tree.help_rows(buf[:start]) or [])}
        return start, [(w, desc.get(w.lower(), "")) for w in words]

    # ---------- handlers（cmd_xxx -> 完整命令路径） ----------
    def cmd_sysname(self, node, tokens):
        name = tokens[1].strip()[:24] if len(tokens) > 1 else ""
        if not name:
            return "Error: Incomplete command found at '^' position."
        self.sysname = name
        if self.available():
            dev_obj = self.tree.cli.device
            dev_obj.sysname = name
            dev_obj.prompt = dev_obj._render_prompt(dev_obj.view_key)
        if self.on_change:
            try:
                self.on_change(name)
            except Exception:
                pass
        return ""

    def cmd_display_version(self):
        if "USG" in self.model.upper():
            return ("Huawei Versatile Routing Platform Software\r\n"
                    f"VRP (R) software, Version 5.170 ({self.model})\r\n"
                    "Copyright (C) 2012-2023 Huawei Technologies Co., Ltd.\r\n"
                    f"HUAWEI {self.model} uptime is 0 day, 0 hour, 5 minutes")
        return ("Huawei Versatile Routing Platform Software\r\n"
                f"VRP (R) software, Version 5.170 ({self.model})\r\n"
                "Copyright (C) 2012-2023 Huawei Technologies Co., Ltd.\r\n"
                f"HUAWEI {self.model} uptime is 0 day, 0 hour, 5 minutes")

    def cmd_display_current_configuration(self):
        return ("#\r\n"
                f" sysname {self.sysname}\r\n"
                "#\r\n"
                "return")

    def cmd_display_interface_brief(self):
        if not self.ports:
            return "Interface                   PHY   Protocol"
        rows = ["Interface                   PHY   Protocol InUti OutUti"
                "   inErrors  outErrors"]
        phy = "up" if self.running else "down"
        for name in self.ports:
            rows.append(f"{name:<27} {phy:<5} {phy:<8}     0%     0%"
                        "          0          0")
        return "\r\n".join(rows)


__all__ = ["STORE", "TreeView", "TreeMixin", "SoftCLI", "model_for",
           "no_cli", "cmdtree_status"]


# eNSP Pro 设备库的全部类型 -> 命令树族 + 实际控制台形态。
# 自检用：证明每一种类型都能取到树，且哪些设备真的用树当命令行。
DEVICE_LIBRARY = [
    ("CE", "CE6800", "switch"),
    ("S", "S5700", "switch"),
    ("NE", "NE40E", "router"),
    ("AR", "AR6700", "router"),
    ("AP", "AirEngine 9700", "ap"),
    ("AC", "AC6605", "ac"),
    ("USG", "USG6000F-E", "usg"),
    ("PC-CLIENT", "PC-CLIENT", "pc"),
    ("PC-SERVER", "PC-SERVER", "pc"),
    ("PC-DUAL", "PC-DUAL", "pc"),
    ("STA", "STA", "sta"),
    ("CLOUD", "CLOUD", "cloud"),
]

_CONSOLE = {
    "tree": "命令树（无固件镜像，? / Tab / 视图都由树提供）",
    "vrp": "真实 VRP 容器（镜像自带 ?，不叠树；树只负责型号映射）",
    "shell": "容器 shell（Linux 命令真实执行，不是 VRP，不叠树）",
    "none": "没有命令行（虚拟网段设备）",
}


def _console_kind(dtype: str) -> str:
    return {"switch": "tree", "ac": "tree", "ap": "tree", "usg": "tree",
            "router": "vrp", "pc": "shell", "sta": "shell",
            "cloud": "none"}.get(dtype, "none")


def cmdtree_status() -> dict:
    """设备库 12 种类型 -> 树族 / 是否有树 / 控制台由谁提供。"""
    rows = []
    for label, model, dtype in DEVICE_LIBRARY:
        fam = None
        ok = False
        err = ""
        if STORE is None:
            err = _IMPORT_ERROR or "命令树没加载"
        elif STORE.is_no_cli(model):
            err = "CLOUD 没有命令行"
        else:
            try:
                with _LOCK:
                    fam = STORE.resolve_model(model)
                    ok = bool(fam) and STORE.exists("_base") and STORE.exists(fam)
                if not ok:
                    err = "树文件缺失，跑 vrp_cmdtree/tools/build_trees.py"
            except Exception as e:
                err = str(e)
        kind = _console_kind(dtype)
        sc = {}
        if HELP_STORE is not None:
            try:
                ht = HELP_STORE.load_for_model(model)
                if ht is not None:
                    sc = status_counts(ht)
            except Exception:
                sc = {}
        rows.append({
            "type": label,
            "model": model,
            "family": fam,
            "tree_ok": bool(ok),
            "console": kind,
            "console_text": _CONSOLE[kind],
            "status_counts": sc,
            "error": err,
        })
    return {
        "types": rows,
        "store": STORE.stats() if STORE is not None else {},
        "error": _IMPORT_ERROR,
    }
