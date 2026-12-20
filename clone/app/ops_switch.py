# -*- coding: utf-8 -*-
"""M5 交换机配置 handler（结构化、事务化、可回滚）。

所有 handler 遵守 §6.6：``handler(ctx: ExecutionContext, args: TypedArgs)
-> ExecutionResult``；一次命令一个事务，校验失败或 reconcile 失败会回滚
内存配置与落盘文件。命令树命中后的 adapter 负责把规范词解析成 TypedArgs，
成功后按 ExecutionResult.view_transition 更新视图。
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import List, Optional, Tuple

from .execution import (ExecutionContext, ExecutionError, ExecutionResult,
                        TypedArgs, execute_handler, parse_id_list, transaction)


# ---------- 类型化参数 ----------
@dataclass
class NameArgs(TypedArgs):
    name: str


@dataclass
class VlanArgs(TypedArgs):
    ids: Tuple[int, ...]
    batch: bool = False


@dataclass
class VlanPortArgs(TypedArgs):
    link_type: str


@dataclass
class PvidArgs(TypedArgs):
    vlan: int


@dataclass
class TrunkVlanArgs(TypedArgs):
    vlans: Tuple[int, ...]
    all_: bool = False


@dataclass
class ToggleArgs(TypedArgs):
    on: bool


@dataclass
class DescriptionArgs(TypedArgs):
    text: str


@dataclass
class IpAddressArgs(TypedArgs):
    address: str = ""
    mask: str = ""
    secondary: bool = False
    dhcp_alloc: bool = False


@dataclass
class RouteArgs(TypedArgs):
    net: str
    mask: str
    gw: str
    preference: Optional[int] = None


@dataclass
class DhcpSelectArgs(TypedArgs):
    mode: str


@dataclass
class DhcpRelayArgs(TypedArgs):
    ip: str


@dataclass
class DhcpGatewayArgs(TypedArgs):
    ips: Tuple[str, ...]


@dataclass
class OspfArgs(TypedArgs):
    pid: int
    router_id: str = ""


@dataclass
class OspfAreaArgs(TypedArgs):
    area: str


@dataclass
class OspfNetworkArgs(TypedArgs):
    net: str
    wild: str


# ---------- 通用工具 ----------
def _view(ctx: ExecutionContext) -> str:
    return (ctx.view_context or {}).get("cli_view", "")


def _is_ipv4(text: str) -> bool:
    try:
        ipaddress.IPv4Address(text)
        return True
    except ValueError:
        return False


def _normalize_mask(mask: str) -> str:
    if str(mask).isdigit():
        p = int(mask)
        if not 0 <= p <= 32:
            raise ExecutionError("PARAM_INVALID",
                                 "Wrong parameter found at '^' position.")
        return str(ipaddress.IPv4Network(f"0.0.0.0/{p}").netmask)
    if not _is_ipv4(mask):
        raise ExecutionError("PARAM_INVALID",
                             "Wrong parameter found at '^' position.")
    return mask


def _int_or_error(text: str, what: str) -> int:
    try:
        return int(text)
    except (TypeError, ValueError):
        raise ExecutionError("PARAM_INVALID", f"invalid {what}: {text!r}")


def _vlan_ids_or_error(toks) -> List[int]:
    """严格解析 VLAN id 列表；越界或格式错误返回 PARAM_INVALID。"""
    ids: List[int] = []
    i = 0
    while i < len(toks):
        t = str(toks[i]).lower()
        if t == "to" and ids and i + 1 < len(toks):
            end = _int_or_error(toks[i + 1], "VLAN id")
            if not 1 <= end <= 4094 or end < ids[-1]:
                raise ExecutionError("PARAM_INVALID", "VLAN id out of range")
            ids.extend(range(ids[-1] + 1, end + 1))
            i += 2
            continue
        v = _int_or_error(toks[i], "VLAN id")
        if not 1 <= v <= 4094:
            raise ExecutionError("PARAM_INVALID", "VLAN id out of range")
        ids.append(v)
        i += 1
    return ids


def _require_ifports(ctx: ExecutionContext) -> List[int]:
    ports = list((ctx.view_context or {}).get("ifports") or [])
    if not ports:
        raise ExecutionError("SEMANTIC_NOT_FOUND", "no interface selected")
    cfg = ctx.config_store
    for idx in ports:
        if idx not in cfg.ports:
            raise ExecutionError("SEMANTIC_NOT_FOUND",
                                 f"interface {idx} does not exist")
    return ports


def _vlanif(ctx: ExecutionContext) -> dict:
    vid = int((ctx.view_context or {}).get("vlan_id") or 0)
    if not 1 <= vid <= 4094:
        raise ExecutionError("SEMANTIC_NOT_FOUND", "no Vlanif selected")
    cfg = ctx.config_store
    if vid not in cfg.vlanifs:
        cfg.vlanifs[vid] = {
            "ip": "", "mask": "", "shutdown": False, "dhcp": "",
            "relay": "", "gw_list": [], "option43": "", "client": False}
    return cfg.vlanifs[vid]


# ---------- handler（固定签名 ctx, args -> ExecutionResult） ----------
def op_sysname(ctx: ExecutionContext, args: NameArgs) -> ExecutionResult:
    name = args.name.strip()
    if not name:
        raise ExecutionError("PARAM_INVALID", "sysname is empty")
    with transaction(ctx) as tx:
        ctx.config_store.sysname = name[:32]
    return ExecutionResult(output="", state_changes=tx.changes)


def op_vlan(ctx: ExecutionContext, args: VlanArgs) -> ExecutionResult:
    cfg = ctx.config_store
    if not args.ids:
        raise ExecutionError("PARAM_INVALID", "VLAN id list is empty")
    if any(int(v) < 1 or int(v) > 4094 for v in args.ids):
        raise ExecutionError("PARAM_INVALID", "VLAN id out of range")
    if not args.batch and len(args.ids) != 1:
        raise ExecutionError("PARAM_INVALID", "single VLAN command needs one id")
    with transaction(ctx) as tx:
        cfg.vlans |= set(args.ids)
    transition = None if args.batch else "vlan"
    return ExecutionResult(output="", state_changes=tx.changes,
                           view_transition=transition)


def op_undo_vlan(ctx: ExecutionContext, args: VlanArgs) -> ExecutionResult:
    cfg = ctx.config_store
    if not args.ids:
        raise ExecutionError("PARAM_INVALID", "VLAN id list is empty")
    if any(int(v) < 1 or int(v) > 4094 for v in args.ids):
        raise ExecutionError("PARAM_INVALID", "VLAN id out of range")
    with transaction(ctx) as tx:
        for vid in args.ids:
            if vid == 1:
                continue
            cfg.vlans.discard(vid)
            for p in cfg.ports.values():
                if p.get("pvid") == vid:
                    p["pvid"] = 1
                if vid in p.get("trunk", []):
                    p["trunk"].remove(vid)
    return ExecutionResult(output="", state_changes=tx.changes)


def op_link_type(ctx: ExecutionContext, args: VlanPortArgs) -> ExecutionResult:
    if args.link_type not in ("access", "trunk", "hybrid"):
        raise ExecutionError("PARAM_INVALID", "bad link type")
    cfg = ctx.config_store
    ports = _require_ifports(ctx)
    with transaction(ctx) as tx:
        for idx in ports:
            p = cfg.ports[idx]
            p["link_type"] = args.link_type
            if args.link_type == "trunk":
                p["trunk"] = [1]
                p["trunk_all"] = False
            elif args.link_type == "hybrid":
                p["pvid"] = 1
                p["tagged"] = []
                p["untagged"] = [1]
            else:
                p["pvid"] = 1
    return ExecutionResult(output="", state_changes=tx.changes)


def op_default_vlan(ctx: ExecutionContext, args: PvidArgs) -> ExecutionResult:
    if not 1 <= args.vlan <= 4094:
        raise ExecutionError("PARAM_INVALID", "VLAN id out of range")
    cfg = ctx.config_store
    ports = _require_ifports(ctx)
    with transaction(ctx) as tx:
        cfg.vlans.add(args.vlan)
        for idx in ports:
            cfg.ports[idx]["pvid"] = args.vlan
    return ExecutionResult(output="", state_changes=tx.changes)


def op_trunk_pvid(ctx: ExecutionContext, args: PvidArgs) -> ExecutionResult:
    return op_default_vlan(ctx, args)


def op_trunk_allow(ctx: ExecutionContext, args: TrunkVlanArgs) -> ExecutionResult:
    cfg = ctx.config_store
    ports = _require_ifports(ctx)
    for idx in ports:
        if cfg.ports[idx].get("link_type") != "trunk":
            raise ExecutionError("SEMANTIC_NOT_FOUND",
                                 "The port is not a trunk port.")
    with transaction(ctx) as tx:
        if not args.all_:
            cfg.vlans |= set(args.vlans)
        for idx in ports:
            p = cfg.ports[idx]
            if args.all_:
                p["trunk_all"] = True
                p["trunk"] = []
            else:
                p["trunk"] = sorted(set(p.get("trunk", [])) | set(args.vlans))
    return ExecutionResult(output="", state_changes=tx.changes)


def op_port_isolate(ctx: ExecutionContext, args: ToggleArgs) -> ExecutionResult:
    cfg = ctx.config_store
    ports = _require_ifports(ctx)
    with transaction(ctx) as tx:
        for idx in ports:
            cfg.ports[idx]["isolate"] = args.on
    return ExecutionResult(output="", state_changes=tx.changes)


def op_stp_edge(ctx: ExecutionContext, args: ToggleArgs) -> ExecutionResult:
    cfg = ctx.config_store
    ports = _require_ifports(ctx)
    with transaction(ctx) as tx:
        for idx in ports:
            cfg.ports[idx]["stp_edged"] = args.on
    return ExecutionResult(output="", state_changes=tx.changes)


def op_shutdown(ctx: ExecutionContext, args: ToggleArgs) -> ExecutionResult:
    cfg = ctx.config_store
    view = _view(ctx)
    if view == "vlanif":
        target = _vlanif(ctx)
        with transaction(ctx) as tx:
            target["shutdown"] = args.on
        return ExecutionResult(output="", state_changes=tx.changes)
    if view == "mgmt":
        with transaction(ctx) as tx:
            cfg.mgmt["shutdown"] = args.on
        return ExecutionResult(output="", state_changes=tx.changes)
    ports = _require_ifports(ctx)
    with transaction(ctx) as tx:
        for idx in ports:
            cfg.ports[idx]["shutdown"] = args.on
    return ExecutionResult(output="", state_changes=tx.changes)


def op_description(ctx: ExecutionContext, args: DescriptionArgs) -> ExecutionResult:
    if _view(ctx) != "iface":
        raise ExecutionError("NOT_IMPLEMENTED", "description in this view")
    cfg = ctx.config_store
    ports = _require_ifports(ctx)
    with transaction(ctx) as tx:
        for idx in ports:
            cfg.ports[idx]["desc"] = args.text
    return ExecutionResult(output="", state_changes=tx.changes)


def op_ip_address(ctx: ExecutionContext, args: IpAddressArgs) -> ExecutionResult:
    cfg = ctx.config_store
    view = _view(ctx)
    ip, mask = args.address, args.mask
    if args.dhcp_alloc:
        if view != "vlanif":
            raise ExecutionError("PARAM_INVALID",
                                 "dhcp-alloc is only valid on Vlanif")
        with transaction(ctx) as tx:
            v = _vlanif(ctx)
            v["client"] = True
            v["ip"] = v["mask"] = ""
        return ExecutionResult(output="", state_changes=tx.changes)
    if not _is_ipv4(ip):
        raise ExecutionError("PARAM_INVALID",
                             "Wrong parameter found at '^' position.")
    mask = _normalize_mask(mask)
    if view == "vlanif":
        with transaction(ctx) as tx:
            v = _vlanif(ctx)
            v["ip"], v["mask"] = ip, mask
        return ExecutionResult(output="", state_changes=tx.changes)
    if view == "mgmt":
        with transaction(ctx) as tx:
            cfg.mgmt["ip"], cfg.mgmt["mask"] = ip, mask
        return ExecutionResult(output="", state_changes=tx.changes)
    if view == "loopback":
        with transaction(ctx) as tx:
            cfg.loopback["ip"], cfg.loopback["mask"] = ip, mask
        return ExecutionResult(output="", state_changes=tx.changes)
    if view != "iface":
        raise ExecutionError("NOT_IMPLEMENTED", "ip address in this view")
    ports = _require_ifports(ctx)
    for idx in ports:
        if cfg.ports[idx].get("portswitch", True):
            raise ExecutionError("SEMANTIC_NOT_FOUND",
                                 "这是二层口，先 undo portswitch 再配 IP。")
    with transaction(ctx) as tx:
        for idx in ports:
            cfg.ports[idx]["ip"] = ip
            cfg.ports[idx]["mask"] = mask
    return ExecutionResult(output="", state_changes=tx.changes)


def op_dhcp_enable(ctx: ExecutionContext, args: ToggleArgs) -> ExecutionResult:
    cfg = ctx.config_store
    with transaction(ctx) as tx:
        cfg.dhcp = args.on
        if not args.on:
            for v in cfg.vlanifs.values():
                v["dhcp"] = ""
    return ExecutionResult(output="", state_changes=tx.changes)


def op_ip_route(ctx: ExecutionContext, args: RouteArgs) -> ExecutionResult:
    if not _is_ipv4(args.net) or not _is_ipv4(args.gw):
        raise ExecutionError("PARAM_INVALID",
                             "Wrong parameter found at '^' position.")
    mask = _normalize_mask(args.mask)
    cfg = ctx.config_store
    with transaction(ctx) as tx:
        cfg.routes = [r for r in cfg.routes
                      if not (r["net"] == args.net and r["mask"] == mask)]
        cfg.routes.append({"net": args.net, "mask": mask, "gw": args.gw})
    return ExecutionResult(output="", state_changes=tx.changes)


def op_ospf(ctx: ExecutionContext, args: OspfArgs) -> ExecutionResult:
    cfg = ctx.config_store
    with transaction(ctx) as tx:
        ospf = dict(cfg.ospf or {})
        ospf["pid"] = args.pid
        if args.router_id:
            if not _is_ipv4(args.router_id):
                raise ExecutionError("PARAM_INVALID",
                                     "Wrong parameter found at '^' position.")
            ospf["router_id"] = args.router_id
        ospf.setdefault("areas", {})
        cfg.ospf = ospf
    return ExecutionResult(output="", state_changes=tx.changes,
                           view_transition="ospf")


def op_ospf_area(ctx: ExecutionContext, args: OspfAreaArgs) -> ExecutionResult:
    if _view(ctx) != "ospf":
        raise ExecutionError("NOT_IMPLEMENTED", "area outside ospf view")
    area = args.area or "0.0.0.0"
    if area == "0":
        area = "0.0.0.0"
    cfg = ctx.config_store
    with transaction(ctx) as tx:
        ospf = dict(cfg.ospf or {"pid": 1, "areas": {}})
        ospf.setdefault("areas", {}).setdefault(area, [])
        cfg.ospf = ospf
    return ExecutionResult(output="", state_changes=tx.changes,
                           view_transition="ospf-area")


def op_ospf_network(ctx: ExecutionContext, args: OspfNetworkArgs) -> ExecutionResult:
    if _view(ctx) not in ("ospf", "ospf-area"):
        raise ExecutionError("NOT_IMPLEMENTED", "network outside ospf view")
    area = (ctx.view_context or {}).get("area") or "0.0.0.0"
    if area == "0":
        area = "0.0.0.0"
    cfg = ctx.config_store
    with transaction(ctx) as tx:
        ospf = dict(cfg.ospf or {"pid": 1, "areas": {}})
        ospf.setdefault("areas", {}).setdefault(area, []).append(
            {"net": args.net, "wild": args.wild})
        cfg.ospf = ospf
    return ExecutionResult(output="", state_changes=tx.changes)


def op_dhcp_select(ctx: ExecutionContext, args: DhcpSelectArgs) -> ExecutionResult:
    if _view(ctx) != "vlanif":
        raise ExecutionError("NOT_IMPLEMENTED", "dhcp select outside vlanif")
    if args.mode not in ("interface", "relay", "global"):
        raise ExecutionError("PARAM_INVALID",
                             "Wrong parameter found at '^' position.")
    if not ctx.config_store.dhcp:
        raise ExecutionError("SEMANTIC_NOT_FOUND", "DHCP is not enabled.")
    with transaction(ctx) as tx:
        _vlanif(ctx)["dhcp"] = args.mode
    return ExecutionResult(output="", state_changes=tx.changes)


def op_dhcp_relay(ctx: ExecutionContext, args: DhcpRelayArgs) -> ExecutionResult:
    if _view(ctx) != "vlanif":
        raise ExecutionError("NOT_IMPLEMENTED", "dhcp relay outside vlanif")
    if not _is_ipv4(args.ip):
        raise ExecutionError("PARAM_INVALID",
                             "Wrong parameter found at '^' position.")
    with transaction(ctx) as tx:
        _vlanif(ctx)["relay"] = args.ip
    return ExecutionResult(output="", state_changes=tx.changes)


def op_dhcp_gateway(ctx: ExecutionContext, args: DhcpGatewayArgs) -> ExecutionResult:
    if _view(ctx) != "vlanif":
        raise ExecutionError("NOT_IMPLEMENTED",
                             "dhcp gateway-list outside vlanif")
    for ip in args.ips:
        if not _is_ipv4(ip):
            raise ExecutionError("PARAM_INVALID",
                                 "Wrong parameter found at '^' position.")
    with transaction(ctx) as tx:
        _vlanif(ctx)["gw_list"] = list(args.ips)
    return ExecutionResult(output="", state_changes=tx.changes)


# ---------- 规范词 -> TypedArgs（迁移期 adapter） ----------
def parse_args(path: str, toks, view: str) -> TypedArgs:
    low = [t.lower() for t in toks]
    if path == "sysname":
        return NameArgs(" ".join(toks[1:]))
    if path in ("vlan", "vlan batch"):
        if path == "vlan batch" or (len(low) > 1 and low[1] == "batch"):
            ids = _vlan_ids_or_error(toks[2:])
            if not ids:
                raise ExecutionError("PARAM_INVALID", "missing VLAN id")
            return VlanArgs(tuple(ids), batch=True)
        if len(low) < 2:
            raise ExecutionError("PARAM_INVALID", "missing VLAN id")
        vid = _int_or_error(toks[1], "VLAN id")
        if not 1 <= vid <= 4094:
            raise ExecutionError("PARAM_INVALID", "VLAN id out of range")
        return VlanArgs((vid,), batch=False)
    if path == "undo vlan":
        ids = _vlan_ids_or_error(toks[2:])
        if not ids:
            raise ExecutionError("PARAM_INVALID", "missing VLAN id")
        return VlanArgs(tuple(ids))
    if path == "port link-type":
        return VlanPortArgs(low[2] if len(low) > 2 else "")
    if path in ("port default vlan", "port trunk pvid vlan"):
        if len(low) < 4:
            raise ExecutionError("PARAM_INVALID", "missing VLAN id")
        return PvidArgs(_int_or_error(toks[-1], "VLAN id"))
    if path == "port trunk allow-pass vlan":
        rest = low[4:] if len(low) > 4 else []
        if any(x in ("all", "a") for x in rest):
            return TrunkVlanArgs((), all_=True)
        ids = parse_id_list(toks[4:])
        if not ids:
            raise ExecutionError("PARAM_INVALID", "missing VLAN list")
        return TrunkVlanArgs(tuple(ids))
    if path in ("shutdown", "undo shutdown"):
        return ToggleArgs(path == "shutdown")
    if path in ("port-isolate enable", "undo port-isolate enable",
                "stp edged-port enable", "undo stp edged-port enable"):
        return ToggleArgs(not path.startswith("undo"))
    if path == "description":
        return DescriptionArgs(" ".join(toks[1:]))
    if path == "ip address":
        if len(low) > 2 and low[2] == "dhcp-alloc":
            return IpAddressArgs(dhcp_alloc=True)
        if len(low) < 4:
            raise ExecutionError("PARAM_INVALID", "missing IP address or mask")
        secondary = len(low) > 4 and low[4] == "secondary"
        return IpAddressArgs(address=toks[2], mask=toks[3],
                             secondary=secondary)
    if path == "dhcp enable":
        return ToggleArgs(True)
    if path == "undo dhcp enable":
        return ToggleArgs(False)
    if path == "ip route-static":
        if len(low) < 5:
            raise ExecutionError("PARAM_INVALID", "missing route parameters")
        pref = None
        if len(low) > 5 and toks[5].isdigit():
            pref = int(toks[5])
        return RouteArgs(toks[2], toks[3], toks[4], pref)
    if path == "ospf":
        pid = _int_or_error(toks[1], "process id") if len(toks) > 1 else 1
        rid = ""
        if "router-id" in low:
            i = low.index("router-id")
            rid = toks[i + 1] if i + 1 < len(toks) else ""
        return OspfArgs(pid, rid)
    if path == "area":
        return OspfAreaArgs(toks[1] if len(toks) > 1 else "0.0.0.0")
    if path == "network":
        if len(low) < 3:
            raise ExecutionError("PARAM_INVALID", "missing network/wildcard")
        return OspfNetworkArgs(toks[1], toks[2])
    if path == "dhcp select":
        return DhcpSelectArgs(low[2] if len(low) > 2 else "")
    if path == "dhcp relay server-ip":
        if len(low) < 4:
            raise ExecutionError("PARAM_INVALID", "missing server ip")
        return DhcpRelayArgs(toks[3])
    if path == "dhcp server gateway-list":
        if len(low) < 4:
            raise ExecutionError("PARAM_INVALID", "missing gateway")
        return DhcpGatewayArgs(tuple(toks[3:]))
    raise ExecutionError("NOT_IMPLEMENTED", f"no typed handler for {path}")


_TABLE = {
    "sysname": op_sysname,
    "vlan": op_vlan,
    "vlan batch": op_vlan,
    "undo vlan": op_undo_vlan,
    "port link-type": op_link_type,
    "port default vlan": op_default_vlan,
    "port trunk pvid vlan": op_trunk_pvid,
    "port trunk allow-pass vlan": op_trunk_allow,
    "port-isolate enable": op_port_isolate,
    "undo port-isolate enable": op_port_isolate,
    "stp edged-port enable": op_stp_edge,
    "shutdown": op_shutdown,
    "undo shutdown": op_shutdown,
    "description": op_description,
    "ip address": op_ip_address,
    "dhcp enable": op_dhcp_enable,
    "undo dhcp enable": op_dhcp_enable,
    "ip route-static": op_ip_route,
    "ospf": op_ospf,
    "area": op_ospf_area,
    "network": op_ospf_network,
    "dhcp select": op_dhcp_select,
    "dhcp relay server-ip": op_dhcp_relay,
    "dhcp server gateway-list": op_dhcp_gateway,
}

# 台账里的 (view_scope, 关键字路径) -> 结构化 handler_id。
LEDGER_HANDLERS = {
    ("system", "sysname"): "op_sysname",
    ("system", "vlan"): "op_vlan",
    ("system", "vlan batch"): "op_vlan",
    ("system", "undo vlan"): "op_undo_vlan",
    ("system", "dhcp enable"): "op_dhcp_enable",
    ("system", "undo dhcp enable"): "op_dhcp_enable",
    ("system", "ip route-static"): "op_ip_route",
    ("system", "ospf"): "op_ospf",
    ("system", "ospf router-id"): "op_ospf",
    ("ospf", "area"): "op_ospf_area",
    ("ospf", "network"): "op_ospf_network",
    ("ospf-area", "network"): "op_ospf_network",
    ("interface", "port link-type"): "op_link_type",
    ("interface", "port default vlan"): "op_default_vlan",
    ("interface", "port trunk allow-pass vlan"): "op_trunk_allow",
    ("interface", "port trunk pvid vlan"): "op_trunk_pvid",
    ("interface", "port-isolate enable"): "op_port_isolate",
    ("interface", "undo port-isolate enable"): "op_port_isolate",
    ("interface", "shutdown"): "op_shutdown",
    ("interface", "undo shutdown"): "op_shutdown",
    ("interface", "description"): "op_description",
    ("interface", "stp edged-port enable"): "op_stp_edge",
    ("interface", "ip address"): "op_ip_address",
    ("interface", "ip address secondary"): "op_ip_address",
    ("vlanif", "ip address"): "op_ip_address",
    ("interface", "dhcp select"): "op_dhcp_select",
    ("interface", "dhcp relay server-ip"): "op_dhcp_relay",
    ("interface", "dhcp server gateway-list"): "op_dhcp_gateway",
    ("vlanif", "dhcp select"): "op_dhcp_select",
    ("vlanif", "dhcp relay server-ip"): "op_dhcp_relay",
    ("vlanif", "dhcp server gateway-list"): "op_dhcp_gateway",
}

# 结构化配置命令的 undo 声明（§6.5）。
UNDO_POLICY = {
    "op_sysname": "none",
    "op_vlan": "dedicated",
    "op_undo_vlan": "none",
    "op_link_type": "none",
    "op_default_vlan": "inverse",
    "op_trunk_pvid": "inverse",
    "op_trunk_allow": "none",
    "op_port_isolate": "inverse",
    "op_stp_edge": "inverse",
    "op_shutdown": "inverse",
    "op_description": "inverse",
    "op_ip_address": "none",
    "op_dhcp_enable": "inverse",
    "op_ip_route": "none",
    "op_ospf": "none",
    "op_ospf_area": "none",
    "op_ospf_network": "none",
    "op_dhcp_select": "none",
    "op_dhcp_relay": "none",
    "op_dhcp_gateway": "none",
}


def inverse_args(handler_id: str, args: TypedArgs):
    """对可逆配置从 TypedArgs 生成 undo 参数；不可逆返回 None。"""
    if UNDO_POLICY.get(handler_id) != "inverse":
        return None
    if handler_id in ("op_shutdown", "op_port_isolate", "op_stp_edge",
                      "op_dhcp_enable"):
        return ToggleArgs(not args.on)
    if handler_id in ("op_default_vlan", "op_trunk_pvid"):
        return PvidArgs(1)
    if handler_id == "op_description":
        return DescriptionArgs("")
    return None


def apply_undo(ctx: ExecutionContext, handler_id: str, args: TypedArgs):
    """通用 undo 入口：优先由 inverse_args 生成反向 TypedArgs。"""
    inv = inverse_args(handler_id, args)
    if inv is None:
        raise ExecutionError("NOT_IMPLEMENTED",
                             f"no inverse undo for {handler_id}")
    fn = next((f for f in _TABLE.values() if f.__name__ == handler_id), None)
    if fn is None:
        raise ExecutionError("NOT_IMPLEMENTED", f"unknown handler {handler_id}")
    return execute_handler(fn, ctx, inv)


def make_adapter(cli, path: str):
    """把结构化 handler 适配成命令树的 (dev, node, tokens) 入口。"""
    def adapter(dev, node, tokens):
        view = getattr(cli, "view", "")
        # description/shutdown 只在已迁移的视图接管，其余视图交回旧实现。
        if path == "description" and view != "iface":
            cli.cmd_description(None, list(tokens))
            return ""
        if path in ("shutdown", "undo shutdown") and view not in (
                "iface", "vlanif", "mgmt"):
            if path == "undo shutdown":
                cli.cmd_undo(None, list(tokens))
            else:
                cli.cmd_shutdown(None, list(tokens))
            return ""
        context = ExecutionContext(
            device_id=getattr(cli.cfg, "dev_id", ""),
            profile=getattr(cli, "tree_model", ""),
            session=cli,
            view_context={
                "cli_view": view,
                "ifports": tuple(getattr(cli, "ifports", []) or ()),
                "vlan_id": getattr(cli, "vlan_id", 0),
                "vlan": getattr(cli, "vlan", 0),
                "area": getattr(cli, "area", "0.0.0.0"),
            },
            config_store=cli.cfg,
            runtime_store={"mac": getattr(cli.cfg, "mac", {})},
            services={"reconcile": lambda changes: cli._changed()},
        )
        try:
            args = parse_args(path, tokens, view)
        except ExecutionError as exc:
            return f"Error: {exc.code}: {exc.message}"
        result = execute_handler(_TABLE[path], context, args)
        if not result.ok:
            return result.output
        if result.view_transition == "vlan":
            cli.vlan = args.ids[0]
            cli.set_view("vlan")
        elif result.view_transition == "ospf":
            cli.set_view("ospf")
        elif result.view_transition == "ospf-area":
            cli.area = args.area
            if cli.area == "0":
                cli.area = "0.0.0.0"
            cli.set_view("ospf-area")
        return result.output
    return adapter


def install(cli) -> int:
    """把交换机的结构化 handler 挂到注册表与命令路径上。"""
    registered = set()
    for path, fn in _TABLE.items():
        hid = fn.__name__
        if hid not in registered:
            cli.handlers.register(hid, fn, source="ops_switch")
            registered.add(hid)
        cli.handlers.set_path(path, make_adapter(cli, path))
    return len(_TABLE)
