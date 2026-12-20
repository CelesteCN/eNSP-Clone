# -*- coding: utf-8 -*-
"""M5：执行契约与配置事务（ADR-005 immediate 模式）。

handler 固定签名：``handler(ctx: ExecutionContext, args: TypedArgs) ->
ExecutionResult``。单条配置命令是一个事务：校验通过后立即提交，失败或
提交异常时恢复配置快照与落盘文件，不留下半完成状态。
"""

from __future__ import annotations

import copy
import json
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


class TypedArgs:
    """类型化参数对象的基类（不是原始命令字符串）。"""


@dataclass
class ExecutionContext:
    device_id: str = ""
    profile: str = ""
    session: Any = None
    view_context: Dict[str, Any] = field(default_factory=dict)
    user_privilege: int = 15
    config_store: Any = None
    runtime_store: Any = None
    services: Dict[str, Any] = field(default_factory=dict)
    cancellation_token: Any = None


@dataclass
class ExecutionResult:
    status: str = "committed"       # committed / failed
    output: str = ""
    state_changes: List[Dict[str, Any]] = field(default_factory=list)
    view_transition: Optional[str] = None
    structured_error: Optional[Dict[str, Any]] = None
    events: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "committed"

    @classmethod
    def failed_result(cls, code: str, message: str) -> "ExecutionResult":
        return cls(status="failed", output=f"Error: {code}: {message}",
                   structured_error={"code": code, "message": message})


class ExecutionError(Exception):
    """handler 内可预期的失败：由事务回滚并转成 ExecutionResult。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# 参与事务快照的配置字段；运行时表（mac/arp/leases）不在这里。
_SNAPSHOT_ATTRS = (
    # 交换机 / 通用
    "sysname", "vlans", "ports", "vlanifs", "mgmt", "stp_enabled",
    "stp_mode", "stp_priority", "stp_root", "routes", "dhcp", "loopback",
    "ospf", "dirty",
    # AC WLAN
    "ssid", "security", "password", "vlan", "auth", "enabled", "pools",
    "capwap", "ap_auth", "aps", "ap_groups", "reg_profiles",
    "ssid_profiles", "sec_profiles", "vap_profiles", "svc",
)


def _snapshot(cfg) -> Dict[str, Any]:
    out = {}
    for name in _SNAPSHOT_ATTRS:
        if hasattr(cfg, name):
            out[name] = copy.deepcopy(getattr(cfg, name))
    return out


def _restore(cfg, snap: Dict[str, Any]) -> None:
    for name, value in snap.items():
        setattr(cfg, name, copy.deepcopy(value))


def _diff(before: Dict[str, Any], after: Dict[str, Any],
          prefix: str = "") -> List[Dict[str, Any]]:
    """生成变更前后值清单，够状态断言与日志使用即可。"""
    changes = []
    try:
        keys = sorted(set(before) | set(after))
    except TypeError:
        keys = sorted(set(before) | set(after), key=str)
    for key in keys:
        a, b = before.get(key), after.get(key)
        if a == b:
            continue
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(a, dict) and isinstance(b, dict):
            changes.extend(_diff(a, b, path))
        else:
            changes.append({"path": path, "before": a, "after": b})
    return changes


class ConfigTransaction:
    """单条命令的配置事务：快照、提交、回滚。"""

    def __init__(self, cfg, on_commit: Optional[Callable] = None):
        self.cfg = cfg
        self.on_commit = on_commit
        self.before: Optional[Dict[str, Any]] = None
        self.file_before: Optional[bytes] = None
        self.changes: List[Dict[str, Any]] = []

    def begin(self) -> None:
        self.before = _snapshot(self.cfg)
        path = getattr(self.cfg, "path", None)
        try:
            self.file_before = path.read_bytes() if path and path.exists() else None
        except OSError:
            self.file_before = None

    def commit(self) -> List[Dict[str, Any]]:
        if self.before is None:
            raise RuntimeError("transaction not begun")
        after = _snapshot(self.cfg)
        self.changes = _diff(self.before, after)
        try:
            if hasattr(self.cfg, "save"):
                self.cfg.save()
        except Exception:
            self.rollback()
            raise
        if self.on_commit is not None:
            try:
                self.on_commit(self.changes)
            except Exception:
                self.rollback()
                raise
        return self.changes

    def rollback(self) -> None:
        if self.before is not None:
            _restore(self.cfg, self.before)
        path = getattr(self.cfg, "path", None)
        if path is not None:
            try:
                if self.file_before is None:
                    if path.exists():
                        path.unlink()
                else:
                    path.write_bytes(self.file_before)
            except OSError:
                pass


def config_lock(cfg):
    """每台设备一把配置锁（§6.3 单写者）；没有显式锁时按对象惰性创建。"""
    lock = getattr(cfg, "_tx_lock", None)
    if lock is None:
        lock = threading.RLock()
        try:
            setattr(cfg, "_tx_lock", lock)
        except Exception:
            pass
    return lock


@contextmanager
def transaction(ctx: ExecutionContext):
    """在 handler 内使用：持单写者锁，正常退出提交，异常回滚。"""
    services = ctx.services or {}
    lock = services.get("lock") or config_lock(ctx.config_store)
    with lock:
        tx = ConfigTransaction(ctx.config_store,
                               on_commit=services.get("reconcile"))
        tx.begin()
        try:
            yield tx
            tx.commit()
        except Exception:
            tx.rollback()
            raise


def execute_handler(handler, ctx: ExecutionContext, args: TypedArgs):
    """调用 M5 handler 的唯一边界；失败统一转成 ExecutionResult。"""
    try:
        result = handler(ctx, args)
        if not isinstance(result, ExecutionResult):
            return ExecutionResult.failed_result(
                "INTERNAL", "handler did not return ExecutionResult")
        return result
    except ExecutionError as exc:
        return ExecutionResult.failed_result(exc.code, exc.message)
    except Exception as exc:
        return ExecutionResult.failed_result(
            "INTERNAL", f"{type(exc).__name__}: {exc}")


def parse_id_list(tokens: List[str]) -> List[int]:
    """解析 VLAN id 列表（支持 10 to 20）。"""
    out: List[int] = []
    i = 0
    while i < len(tokens):
        t = tokens[i].lower()
        if t == "to" and out and i + 1 < len(tokens):
            try:
                end = int(tokens[i + 1])
            except ValueError:
                break
            out.extend(range(out[-1] + 1, end + 1))
            i += 2
            continue
        if t.isdigit():
            out.append(int(t))
        i += 1
    return [v for v in out if 1 <= v <= 4094]


def state_to_json(state: Dict[str, Any]) -> str:
    return json.dumps(state, ensure_ascii=False, sort_keys=True, default=str)
