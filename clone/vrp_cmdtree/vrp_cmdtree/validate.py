# -*- coding: utf-8 -*-
"""M2a：命令校验（语法 + 参数类型 + 范围）。

只做离线校验，不接执行链：执行仍走现有 handler（M4 再把校验接进分发）。
错误码沿用 V2 §4.7：

    SYNTAX_UNKNOWN / SYNTAX_INCOMPLETE / SYNTAX_AMBIGUOUS / PARAM_INVALID

用法：
    res = validate_line(tree, "system", "vlan 5000")
    if not res.ok: print(res.code, res.message, res.position)
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SYNTAX_UNKNOWN = "SYNTAX_UNKNOWN"
SYNTAX_INCOMPLETE = "SYNTAX_INCOMPLETE"
SYNTAX_AMBIGUOUS = "SYNTAX_AMBIGUOUS"
PARAM_INVALID = "PARAM_INVALID"

_IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
_MAC_RE = re.compile(r"^([0-9a-fA-F]{4}[-:.]){2}[0-9a-fA-F]{4}$")
_MAC6_RE = re.compile(r"^([0-9a-fA-F]{2}-){5}[0-9a-fA-F]{2}$")
_IFNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9/._-]*$")
_NUMBER_RE = re.compile(r"^\d+$")
_AREA_RE = re.compile(r"^\d+(\.\d+){0,3}$")
_VLAN_LIST_RE = re.compile(r"^\d+([,-]\d+)*$")


@dataclass
class Result:
    ok: bool
    code: str = ""
    message: str = ""
    token_index: int = -1
    position: int = 0
    slot: object = None

    def __bool__(self):
        return self.ok

    def __repr__(self):
        return "Result(%s, %s, %r)" % (self.ok, self.code, self.message)


def _ok():
    return Result(True)


def _bad(code, message, token_index, position, slot=None):
    return Result(False, code, message, token_index, position, slot)


def _caret(tokens, index):
    """token 在原始行里的字符位置。"""
    if index <= 0:
        return 0
    return len(" ".join(tokens[:index])) + 1


def _is_int(text):
    return bool(_NUMBER_RE.match(text or ""))


def _check_ipv4(v):
    if not _IPV4_RE.match(v):
        return False
    for part in v.split("."):
        if len(part) > 3 or int(part) > 255:
            return False
    return True


def _check_mask(v):
    """掩码要么是 0-32，要么是连续的 255.255.x.0 形式。"""
    if _is_int(v):
        return 0 <= int(v) <= 32
    if not _check_ipv4(v):
        return False
    m = 0
    for part in v.split("."):
        m = (m << 8) | int(part)
    inv = (~m) & 0xFFFFFFFF
    return (inv & (inv + 1)) == 0


def check_value(slot, value: str) -> str:
    """返回空串表示通过，否则返回原因。"""
    v = value or ""
    if not v:
        return "empty value"
    typ = (getattr(slot, "type", "") or "text").lower()
    lo = getattr(slot, "min", None)
    hi = getattr(slot, "max", None)

    # 1) spec 写了 <a-b>：按数值范围校验
    if lo is not None and hi is not None:
        if not _is_int(v):
            return "expects a number in %d-%d" % (lo, hi)
        n = int(v)
        if n < lo or n > hi:
            return "out of range %d-%d" % (lo, hi)
        return ""

    # 2) 类型校验
    if typ in ("vlan-id", "vlan"):
        if not _is_int(v) or not (1 <= int(v) <= 4094):
            return "expects a VLAN ID (1-4094)"
    elif typ == "vlan-list":
        if not _VLAN_LIST_RE.match(v):
            return "expects a VLAN list"
    elif typ == "ipv4":
        if not _check_ipv4(v):
            return "expects an IPv4 address"
    elif typ == "ipv4-mask":
        if not _check_mask(v):
            return "expects a mask (255.255.255.0 or 24)"
    elif typ == "ipv6":
        if ":" not in v or not re.match(r"^[0-9a-fA-F:]+$", v):
            return "expects an IPv6 address"
    elif typ == "mac":
        if not (_MAC_RE.match(v) or _MAC6_RE.match(v)):
            return "expects a MAC address"
    elif typ == "ifname":
        if not _IFNAME_RE.match(v) or not any(c.isdigit() for c in v):
            return "expects an interface name"
    elif typ == "iftype":
        if not re.match(r"^[A-Za-z][A-Za-z0-9-]*$", v):
            return "expects an interface type"
    elif typ == "ifnumber":
        if not re.match(r"^[0-9/]+$", v):
            return "expects an interface number"
    elif typ in ("number", "slot-id", "member-id", "port-id",
                 "as-number", "process-id", "acl-number"):
        if not _is_int(v):
            return "expects a number"
    elif typ == "area-id":
        if not _AREA_RE.match(v):
            return "expects an area ID"
    elif typ == "state":
        if not re.match(r"^[a-z][a-z-]*$", v):
            return "expects a state name"
    elif typ == "ssid":
        if len(v) > 32:
            return "SSID too long (max 32)"
    elif typ == "ifrange":
        # 接口范围是 "GE1/0/1 to GE1/0/4" 这种多 token 值，M2a 不拆，交给后续阶段
        pass
    return ""


def _current_slot(node, index):
    slots = list(getattr(node, "slots", ()) or ())
    if not slots:
        return None
    if index < len(slots):
        return slots[index]
    if getattr(slots[-1], "repeat", False):
        return slots[-1]
    return None


def _children(node, root):
    return getattr(root, "nodes", {}) if node is None else getattr(node, "children", {})


def validate_tokens(tree, view_key, tokens):
    view = tree.views.get(view_key) if tree is not None else None
    if view is None:
        return _bad(SYNTAX_UNKNOWN, "unknown view %r" % view_key, 0, 0)
    if not tokens:
        return _bad(SYNTAX_INCOMPLETE, "empty command", 0, 0)

    node = None
    slot_index = 0
    for i, tok in enumerate(tokens):
        children = _children(node, view)
        key = tok.lower()
        exact = children.get(key)
        if exact is not None:
            node = exact
            slot_index = 0
            continue
        names = [k for k in children if k.startswith(key)]
        if len(names) == 1:
            node = children[names[0]]
            slot_index = 0
            continue
        if len(names) > 1:
            return _bad(SYNTAX_AMBIGUOUS,
                        "ambiguous command %r: %s" % (tok, ", ".join(sorted(names))),
                        i, _caret(tokens, i))
        slot = _current_slot(node, slot_index)
        if slot is None:
            return _bad(SYNTAX_UNKNOWN, "unknown keyword %r" % tok,
                        i, _caret(tokens, i))
        reason = check_value(slot, tok)
        if reason:
            return _bad(PARAM_INVALID,
                        "%s: %s" % (slot.spec, reason),
                        i, _caret(tokens, i), slot)
        slot_index += 1

    if node is None:
        return _bad(SYNTAX_INCOMPLETE, "incomplete command", len(tokens),
                    len(" ".join(tokens)))
    if node.children and not node.slots and not getattr(node, "allow_end", False):
        return _bad(SYNTAX_INCOMPLETE,
                    "incomplete command: %s needs a subcommand"
                    % " ".join(tokens),
                    len(tokens), len(" ".join(tokens)))
    if node.slots and not node.children:
        required = [s for s in node.slots if not getattr(s, "optional", False)]
        if slot_index < len(required):
            return _bad(SYNTAX_INCOMPLETE,
                        "incomplete command: missing %s" % required[slot_index].spec,
                        len(tokens), len(" ".join(tokens)))
    return _ok()


def validate_line(tree, view_key, line):
    raw = (line or "").strip()
    if not raw:
        return _bad(SYNTAX_INCOMPLETE, "empty command", 0, 0)
    return validate_tokens(tree, view_key, raw.split())
