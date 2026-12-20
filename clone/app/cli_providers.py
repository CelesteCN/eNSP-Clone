# -*- coding: utf-8 -*-
"""动态候选 Provider（Phase 1）。

Provider 只认 ``Slot.type``，不认命令名、不做字符串包含判断：

    ifname / iftype / ifnumber     -> InterfaceProvider
    vlan-id / vlan-list            -> VlanProvider
    ssid / profile:*               -> ProfileProvider
    ap-id / ap-name / ap-mac       -> ApProvider
    acl-id / area-id               -> AclProvider / AreaProvider

Provider 只读 ``cli.cfg``，不执行命令、不写状态。Phase 1 不接旧帮助表；
旧表独有命令先返回空候选，Phase 2 把它们补进 spec 后再接。
"""

from __future__ import annotations

from typing import Any, Iterable

from .cli_candidates import Candidate
from .cli_position import Position


class ProviderRegistry:
    def __init__(self):
        self._by_type: dict[str, list[Any]] = {}

    def register(self, provider: Any) -> "ProviderRegistry":
        for typ in getattr(provider, "types", ()) or ():
            self._by_type.setdefault(str(typ), []).append(provider)
        return self

    def for_type(self, typ: str) -> list[Any]:
        return list(self._by_type.get(typ or "text", ()))

    def types(self) -> list[str]:
        return sorted(self._by_type)


def _keys(mapping: Any) -> list[str]:
    if not isinstance(mapping, dict):
        return []
    return [str(k) for k in mapping.keys()]


def _cand(word: str, source: str, help_text: str = "") -> Candidate:
    return Candidate(str(word), help_text, kind="value", source=source)


class InterfaceProvider:
    name = "interface"
    types = ("ifname", "iftype", "ifnumber")

    def candidates(self, pos: Position, cli: Any) -> Iterable[Candidate]:
        cfg = getattr(cli, "cfg", None)
        if cfg is None:
            return []
        names: list[str] = []
        if_name = getattr(cli, "if_name", None)
        if callable(if_name):
            try:
                for i in range(int(getattr(cfg, "port_count", 0) or 0)):
                    names.append(str(if_name(i)))
            except Exception:
                pass
        for vid in sorted(getattr(cfg, "vlanifs", {}) or {}, key=lambda x: str(x)):
            names.append(f"Vlanif{vid}")
        names.append("MEth0/0/0")
        names = list(dict.fromkeys(names))
        typ = getattr(pos.slot, "type", "ifname")

        if typ == "ifname":
            return [_cand(n, self.name, "Interface") for n in names]
        if typ == "iftype":
            prefixes = []
            for n in names:
                p = ""
                for ch in n:
                    if ch.isdigit():
                        break
                    p += ch
                if p:
                    prefixes.append(p)
            return [_cand(n, self.name, "Interface type")
                    for n in dict.fromkeys(prefixes)]
        # ifnumber：看前一个 token 是不是接口类型
        before = pos.tokens[-1] if pos.tokens else ""
        out = []
        for n in names:
            if before and not n.lower().startswith(before.lower()):
                continue
            tail = n[len(before):] if before else n
            out.append(_cand(tail.lstrip("/") or n, self.name, n))
        return out


class VlanProvider:
    name = "vlan"
    types = ("vlan-id", "vlan-list")

    def candidates(self, pos: Position, cli: Any) -> Iterable[Candidate]:
        cfg = getattr(cli, "cfg", None)
        vlans = getattr(cfg, "vlans", ()) if cfg is not None else ()
        try:
            vals = sorted(int(v) for v in vlans)
        except Exception:
            vals = []
        return [_cand(str(v), self.name, "VLAN") for v in vals]


class ProfileProvider:
    name = "profile"
    types = ("ssid", "profile:ssid", "profile:security", "profile:vap",
             "profile:ap-group", "profile:regulatory")

    _ATTR = {
        "ssid": "ssid_profiles",
        "profile:ssid": "ssid_profiles",
        "profile:security": "sec_profiles",
        "profile:vap": "vap_profiles",
        "profile:ap-group": "ap_groups",
        "profile:regulatory": "reg_profiles",
    }

    def candidates(self, pos: Position, cli: Any) -> Iterable[Candidate]:
        cfg = getattr(cli, "cfg", None)
        if cfg is None:
            return []
        typ = getattr(pos.slot, "type", "")
        attr = self._ATTR.get(typ, "")
        if not attr:
            return []
        names = _keys(getattr(cfg, attr, {}))
        return [_cand(n, self.name, typ.replace("profile:", "")) for n in names]


class ApProvider:
    name = "ap"
    types = ("ap-id", "ap-name", "ap-mac")

    def candidates(self, pos: Position, cli: Any) -> Iterable[Candidate]:
        cfg = getattr(cli, "cfg", None)
        aps = getattr(cfg, "aps", {}) if cfg is not None else {}
        if not isinstance(aps, dict):
            return []
        typ = getattr(pos.slot, "type", "ap-id")
        out = []
        for key, info in aps.items():
            info = info if isinstance(info, dict) else {}
            if typ == "ap-id":
                out.append(_cand(str(key), self.name,
                                 str(info.get("name") or "")))
            elif typ == "ap-name":
                name = info.get("name")
                if name:
                    out.append(_cand(str(name), self.name, str(key)))
            elif typ == "ap-mac":
                mac = info.get("mac")
                if mac:
                    out.append(_cand(str(mac), self.name, str(key)))
        return out



class AclProvider:
    """M6：访问控制列表编号候选（读运行时配置，不猜值）。"""
    name = "acl"
    types = ("acl-id",)

    def candidates(self, pos: Position, cli: Any) -> Iterable[Candidate]:
        cfg = getattr(cli, "cfg", None)
        if cfg is None:
            return []
        acls = getattr(cfg, "acls", None)
        if isinstance(acls, dict):
            vals = sorted(str(k) for k in acls)
        elif isinstance(acls, (list, tuple, set)):
            vals = sorted(str(x) for x in acls)
        else:
            vals = []
        return [_cand(v, self.name, "ACL") for v in dict.fromkeys(vals)]


class AreaProvider:
    """M6：OSPF 区域候选（从已配置区域读取，不虚构区域号）。"""
    name = "area"
    types = ("area-id",)

    def candidates(self, pos: Position, cli: Any) -> Iterable[Candidate]:
        cfg = getattr(cli, "cfg", None)
        if cfg is None:
            return []
        areas = getattr(cfg, "ospf_areas", None)
        if not isinstance(areas, dict):
            ospf = getattr(cfg, "ospf", None)
            areas = (ospf or {}).get("areas") if isinstance(ospf, dict) else None
        if not isinstance(areas, dict):
            return []
        vals = sorted(str(k) for k in areas)
        return [_cand(v, self.name, "OSPF area") for v in vals]

_REGISTRY: ProviderRegistry | None = None


def default_registry() -> ProviderRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = ProviderRegistry()
        for p in (InterfaceProvider(), VlanProvider(), ProfileProvider(),
                  ApProvider(), AclProvider(), AreaProvider()):
            _REGISTRY.register(p)
    return _REGISTRY
