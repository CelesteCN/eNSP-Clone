# -*- coding: utf-8 -*-
"""Spec 参数类型常量与构建校验。

Phase 2 只把类型用于帮助/补全，执行链不读这些字段。
"""

from __future__ import annotations

from typing import Iterable, List, Tuple

# Provider 相关类型：这些类型的参数位必须有明确类型，不能用默认 text。
PROVIDER_TYPES = {
    "ifname", "iftype", "ifnumber",
    "vlan-id", "vlan-list",
    "ipv4", "ipv4-mask", "ipv6",
    "mac",
    "ssid",
    "profile:ssid", "profile:security", "profile:vap",
    "profile:ap-group", "profile:regulatory",
    "ap-id", "ap-name", "ap-mac",
    "state",
}

# 允许出现在 spec 里的类型；不在表里的构建失败。
ALLOWED_TYPES = PROVIDER_TYPES | {
    "text", "number", "port-id", "slot-id", "member-id",
    "acl-id", "acl-number", "area-id", "as-number", "process-id",
    "vlan", "ifrange", "password", "name", "string",
}

# 这些命令路径上的参数位必须带 Provider 类型；用于构建告警/门禁。
# 只列 Phase 2 明确要收敛的命令，避免把纯数字/描述文本也强行分类。
REQUIRED_TYPED_PATHS = {
    "ping": ("ipv4",),
    "tracert": ("ipv4",),
    "telnet": ("ipv4",),
    "ip address": ("ipv4", "ipv4-mask"),
    "vlan": ("vlan-id",),
    "undo vlan": ("vlan-id",),
    "display vlan": ("vlan-id",),
    "vlan batch": ("vlan-id",),
    "interface": ("ifname",),
    "interface range": ("ifrange",),
    "port default vlan": ("vlan-id",),
    "port trunk pvid vlan": ("vlan-id",),
    "port trunk allow-pass vlan": ("vlan-list",),
    "port trunk permit-pass vlan": ("vlan-list",),
    "ap": ("ap-id",),
    "ap-id": ("ap-id",),
    "ap-name": ("ap-name",),
    "display ap by-ssid": ("ssid",),
    "display ap by-state": ("state",),
    "display ap ap-group": ("profile:ap-group",),
    "display ap online-fail-record mac": ("mac",),
    "ssid-profile name": ("profile:ssid",),
    "security-profile name": ("profile:security",),
    "vap-profile name": ("profile:vap",),
    "ap-group name": ("profile:ap-group",),
    "regulatory-domain-profile name": ("profile:regulatory",),
}


def is_known(typ: str) -> bool:
    return (typ or "text") in ALLOWED_TYPES


def validate_slot_types(tree) -> List[str]:
    """返回未知类型列表；空列表表示通过。"""
    errors: List[str] = []
    for vk, view in tree.views.items():
        for node in view.nodes.values():
            for n in node.walk():
                for s in n.slots:
                    if not is_known(s.type):
                        errors.append(f"{vk}:{n.name}:{s.spec}:{s.type}")
    return errors


def missing_required_types(tree) -> List[str]:
    """检查 REQUIRED_TYPED_PATHS 对应路径的参数位是否都有非 text 类型。

    路径按当前节点名拼接，参数位不进入路径。只做构建告警，不阻断
    Phase 2 的历史数据；Phase 2 收敛后再作为门禁。
    """
    missing: List[str] = []
    def walk(node, path):
        cur = path + [node.name.lower()]
        if node.slots:
            joined = " ".join(cur)
            need = REQUIRED_TYPED_PATHS.get(joined)
            if need:
                for s in node.slots:
                    if (s.type or "text") == "text":
                        missing.append(f"{joined}:{s.spec}")
            elif cur and cur[-1] in ("interface", "vlan", "ping"):
                # 常见入口没有类型，给一条告警，便于逐步补
                if any((s.type or "text") == "text" for s in node.slots):
                    missing.append(" ".join(cur) + ":" +
                                   ",".join(s.spec for s in node.slots))
        for c in node.children.values():
            walk(c, cur)
    for vk, view in tree.views.items():
        for node in view.nodes.values():
            walk(node, [])
    return sorted(set(missing))
