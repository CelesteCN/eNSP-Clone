# -*- coding: utf-8 -*-
"""M5 AC 配置 handler（结构化、事务化）。

覆盖 AC6605 声明配置命令中执行树可达的模板/导航命令；与交换机共享的
sysname / vlan / undo vlan 直接复用 ops_switch 的 handler 与参数解析。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from . import ops_switch
from .execution import (ExecutionContext, ExecutionError, ExecutionResult,
                        TypedArgs, execute_handler, parse_id_list, transaction)
from .ops_switch import NameArgs, VlanArgs


@dataclass
class WlanEnterArgs(TypedArgs):
    wlan_id: int = 1


@dataclass
class ProfileNameArgs(TypedArgs):
    kind: str
    name: str


@dataclass
class ApIdArgs(TypedArgs):
    ap_id: str
    mac: str


@dataclass
class ApGroupNameArgs(TypedArgs):
    name: str


@dataclass
class CountryArgs(TypedArgs):
    country: str


@dataclass
class SsidArgs(TypedArgs):
    ssid: str


@dataclass
class ForwardModeArgs(TypedArgs):
    mode: str


@dataclass
class ServiceVlanArgs(TypedArgs):
    vlan: int


@dataclass
class RadioArgs(TypedArgs):
    radio_id: int = 0


def _view(ctx: ExecutionContext) -> str:
    return (ctx.view_context or {}).get("cli_view", "")


def _name(ctx: ExecutionContext) -> str:
    return (ctx.view_context or {}).get("name", "")


def _ap_id(ctx: ExecutionContext) -> str:
    return (ctx.view_context or {}).get("ap_id", "")


def op_ac_wlan(ctx: ExecutionContext, args: WlanEnterArgs) -> ExecutionResult:
    return ExecutionResult(output="", view_transition="wlan")


def op_ac_radio(ctx: ExecutionContext, args: RadioArgs) -> ExecutionResult:
    if _view(ctx) != "ap-group":
        raise ExecutionError("NOT_IMPLEMENTED", "radio outside ap-group")
    return ExecutionResult(output="", view_transition="ap-group-radio")


def op_ac_ap_group(ctx: ExecutionContext, args: ApGroupNameArgs) -> ExecutionResult:
    name = args.name.strip()
    if not name:
        raise ExecutionError("PARAM_INVALID", "missing AP group name")
    cfg = ctx.config_store
    with transaction(ctx) as tx:
        cfg.ap_groups.setdefault(name, {"reg": "", "vaps": []})
    return ExecutionResult(output="", state_changes=tx.changes,
                           view_transition="ap-group")


def op_ac_ap_id(ctx: ExecutionContext, args: ApIdArgs) -> ExecutionResult:
    aid = args.ap_id.strip()
    mac = args.mac.replace(".", "-").strip()
    if not aid or not mac:
        raise ExecutionError("PARAM_INVALID", "missing AP id or MAC")
    cfg = ctx.config_store
    with transaction(ctx) as tx:
        ap = cfg.aps.setdefault(aid, {"mac": mac, "name": "",
                                      "group": "default"})
        ap["mac"] = mac
        cfg.enabled = True
    return ExecutionResult(output="", state_changes=tx.changes,
                           view_transition="ap")


def op_ac_open_profile(ctx: ExecutionContext, args: ProfileNameArgs) -> ExecutionResult:
    name = args.name.strip()
    if not name:
        raise ExecutionError("PARAM_INVALID", "missing profile name")
    cfg = ctx.config_store
    defaults = {
        "regulatory-domain-profile name": ("reg_profiles",
                                            {"country": "CN"}, "reg-prof"),
        "ssid-profile name": ("ssid_profiles", {"ssid": name}, "ssid-prof"),
        "security-profile name": ("sec_profiles",
                                   {"policy": "open", "password": ""},
                                   "sec-prof"),
        "vap-profile name": ("vap_profiles",
                              {"forward": "direct-forward", "vlan": 0,
                               "ssid_profile": "", "sec_profile": ""},
                              "vap-prof"),
    }
    if args.kind not in defaults:
        raise ExecutionError("NOT_IMPLEMENTED", f"unknown profile {args.kind}")
    attr, default, target_view = defaults[args.kind]
    table = getattr(cfg, attr)
    if name in table:
        # 已存在就不改配置；仅进入视图（对应旧实现 setdefault 行为）
        return ExecutionResult(output="", state_changes=[],
                               view_transition=target_view)
    with transaction(ctx) as tx:
        table[name] = dict(default)
    return ExecutionResult(output="", state_changes=tx.changes,
                           view_transition=target_view)


def op_ac_country(ctx: ExecutionContext, args: CountryArgs) -> ExecutionResult:
    country = args.country.strip().upper()
    if not country:
        raise ExecutionError("PARAM_INVALID", "missing country code")
    cfg = ctx.config_store
    name = _name(ctx)
    with transaction(ctx) as tx:
        p = cfg.reg_profiles.setdefault(name, {"country": "CN"})
        p["country"] = country
        cfg.enabled = True
    return ExecutionResult(output="", state_changes=tx.changes)


def op_ac_ssid(ctx: ExecutionContext, args: SsidArgs) -> ExecutionResult:
    ssid = args.ssid.strip()[:32]
    if not ssid:
        raise ExecutionError("PARAM_INVALID", "missing ssid")
    cfg = ctx.config_store
    name = _name(ctx)
    with transaction(ctx) as tx:
        p = cfg.ssid_profiles.setdefault(name, {"ssid": name})
        p["ssid"] = ssid
        cfg.ssid = ssid
        cfg.enabled = True
    return ExecutionResult(output="", state_changes=tx.changes)


def op_ac_forward_mode(ctx: ExecutionContext, args: ForwardModeArgs) -> ExecutionResult:
    if args.mode not in ("direct-forward", "tunnel-forward"):
        raise ExecutionError("PARAM_INVALID", "bad forward mode")
    cfg = ctx.config_store
    name = _name(ctx)
    with transaction(ctx) as tx:
        p = cfg.vap_profiles.setdefault(
            name, {"forward": "direct-forward", "vlan": 0,
                   "ssid_profile": "", "sec_profile": ""})
        p["forward"] = args.mode
        cfg.enabled = True
    return ExecutionResult(output="", state_changes=tx.changes)


def op_ac_service_vlan(ctx: ExecutionContext, args: ServiceVlanArgs) -> ExecutionResult:
    if not 1 <= args.vlan <= 4094:
        raise ExecutionError("PARAM_INVALID", "VLAN id out of range")
    cfg = ctx.config_store
    name = _name(ctx)
    with transaction(ctx) as tx:
        p = cfg.vap_profiles.setdefault(
            name, {"forward": "direct-forward", "vlan": 0,
                   "ssid_profile": "", "sec_profile": ""})
        p["vlan"] = args.vlan
        cfg.vlans.add(args.vlan)
        cfg.vlan = args.vlan
        cfg.enabled = True
    return ExecutionResult(output="", state_changes=tx.changes)


# ---------- 参数解析 ----------
def parse_switch_shared(path, toks, view):
    if path == "sysname":
        return NameArgs(" ".join(toks[1:]))
    if path in ("vlan", "vlan batch"):
        low = [t.lower() for t in toks]
        if path == "vlan batch" or (len(low) > 1 and low[1] == "batch"):
            ids = parse_id_list(toks[2:])
            if not ids:
                raise ExecutionError("PARAM_INVALID", "missing VLAN id")
            return VlanArgs(tuple(ids), batch=True)
        if len(low) < 2:
            raise ExecutionError("PARAM_INVALID", "missing VLAN id")
        try:
            vid = int(toks[1])
        except (TypeError, ValueError):
            raise ExecutionError("PARAM_INVALID", "invalid VLAN id")
        return VlanArgs((vid,), batch=False)
    if path == "undo vlan":
        ids = parse_id_list(toks[2:])
        if not ids:
            raise ExecutionError("PARAM_INVALID", "missing VLAN id")
        return VlanArgs(tuple(ids))
    raise ExecutionError("NOT_IMPLEMENTED", f"no AC parser for {path}")


def parse_args(path: str, toks, view: str) -> TypedArgs:
    low = [t.lower() for t in toks]
    if path in ("sysname", "vlan", "vlan batch", "undo vlan"):
        return parse_switch_shared(path, toks, view)
    if path == "wlan":
        return WlanEnterArgs(int(toks[1]) if len(toks) > 1 and toks[1].isdigit() else 1)
    if path == "radio":
        return RadioArgs(int(toks[1]) if len(toks) > 1 and toks[1].isdigit() else 0)
    if path in ("ap-group name",):
        return ApGroupNameArgs(" ".join(toks[2:]))
    if path == "ap-id":
        if "ap-mac" in low:
            i = low.index("ap-mac")
            mac = toks[i + 1] if i + 1 < len(toks) else ""
        else:
            mac = toks[-1] if len(toks) > 1 else ""
        return ApIdArgs(toks[1] if len(toks) > 1 else "", mac)
    if path in ("regulatory-domain-profile name", "ssid-profile name",
                "security-profile name", "vap-profile name"):
        return ProfileNameArgs(path, " ".join(toks[2:]))
    if path == "country-code":
        return CountryArgs(toks[1] if len(toks) > 1 else "")
    if path == "ssid":
        return SsidArgs(" ".join(toks[1:]))
    if path == "forward-mode":
        return ForwardModeArgs(low[1] if len(low) > 1 else "")
    if path == "service-vlan":
        raw = low[-1] if len(low) > 1 else ""
        try:
            vlan = int(raw)
        except ValueError:
            raise ExecutionError("PARAM_INVALID", "invalid VLAN id")
        return ServiceVlanArgs(vlan)
    raise ExecutionError("NOT_IMPLEMENTED", f"no typed handler for {path}")


_TABLE = {
    "sysname": ops_switch.op_sysname,
    "vlan": ops_switch.op_vlan,
    "vlan batch": ops_switch.op_vlan,
    "undo vlan": ops_switch.op_undo_vlan,
    "wlan": op_ac_wlan,
    "radio": op_ac_radio,
    "ap-group name": op_ac_ap_group,
    "ap-id": op_ac_ap_id,
    "regulatory-domain-profile name": op_ac_open_profile,
    "ssid-profile name": op_ac_open_profile,
    "security-profile name": op_ac_open_profile,
    "vap-profile name": op_ac_open_profile,
    "country-code": op_ac_country,
    "ssid": op_ac_ssid,
    "forward-mode": op_ac_forward_mode,
    "service-vlan": op_ac_service_vlan,
}

# 台账里的 (view_scope, 关键字路径) -> 结构化 handler_id。
LEDGER_HANDLERS = {
    ("system", "sysname"): "op_sysname",
    ("system", "vlan"): "op_vlan",
    ("system", "vlan batch"): "op_vlan",
    ("system", "undo vlan"): "op_undo_vlan",
    ("system", "wlan"): "op_ac_wlan",
    ("wlan", "ap-id ap-mac"): "op_ac_ap_id",
    ("wlan", "ap-group name"): "op_ac_ap_group",
    ("ap-group", "radio"): "op_ac_radio",
    ("wlan", "ssid-profile name"): "op_ac_open_profile",
    ("wlan", "security-profile name"): "op_ac_open_profile",
    ("wlan", "vap-profile name"): "op_ac_open_profile",
    ("wlan", "regulatory-domain-profile name"): "op_ac_open_profile",
    ("ssid-prof", "ssid"): "op_ac_ssid",
    ("vap-prof", "forward-mode"): "op_ac_forward_mode",
    ("vap-prof", "service-vlan vlan-id"): "op_ac_service_vlan",
    ("reg-prof", "country-code"): "op_ac_country",
}

UNDO_POLICY = {
    "op_sysname": "none",
    "op_vlan": "dedicated",
    "op_undo_vlan": "none",
    "op_ac_wlan": "none",
    "op_ac_radio": "none",
    "op_ac_ap_group": "none",
    "op_ac_ap_id": "none",
    "op_ac_open_profile": "none",
    "op_ac_country": "none",
    "op_ac_ssid": "none",
    "op_ac_forward_mode": "none",
    "op_ac_service_vlan": "none",
}


def make_adapter(cli, path: str):
    def adapter(dev, node, tokens):
        view = getattr(cli, "view", "")
        context = ExecutionContext(
            device_id=getattr(cli.cfg, "dev_id", getattr(cli, "dev_name", "")),
            profile=getattr(cli, "tree_model", ""),
            session=cli,
            view_context={
                "cli_view": view,
                "name": getattr(cli, "name", ""),
                "ap_id": getattr(cli, "ap_id", ""),
                "vlan_id": getattr(cli, "vlan_id", 0),
                "if_idx": getattr(cli, "if_idx", 0),
                "area": getattr(cli, "area", "0.0.0.0"),
            },
            config_store=cli.cfg,
            services={"reconcile": lambda changes: cli._on_reconcile()},
        )
        try:
            args = parse_args(path, tokens, view)
        except ExecutionError as exc:
            return f"Error: {exc.code}: {exc.message}"
        result = execute_handler(_TABLE[path], context, args)
        if not result.ok:
            return result.output
        if result.view_transition == "vlan":
            cli.vlan_id = args.ids[0]
            cli.set_view("vlan")
        elif result.view_transition:
            target = result.view_transition
            if isinstance(args, ProfileNameArgs):
                cli.name = args.name
            elif isinstance(args, ApGroupNameArgs):
                cli.name = args.name
            elif isinstance(args, ApIdArgs):
                cli.ap_id = args.ap_id
            cli.set_view(target)
        return result.output
    return adapter


def install(cli) -> int:
    registered = set()
    for path, fn in _TABLE.items():
        hid = fn.__name__
        if hid not in registered:
            cli.handlers.register(hid, fn, source="ops_ac")
            registered.add(hid)
        cli.handlers.set_path(path, make_adapter(cli, path))
    return len(_TABLE)
