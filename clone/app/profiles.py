# -*- coding: utf-8 -*-
"""M6：设备 Profile 注册表与治理规则（V2 §5）。

Profile 是纯声明数据（``profiles.json``），描述型号 / 命令族 / 能力 /
接口命名 / 版本登记 / 覆盖声明；Engine 不在这里，运行层只按 Profile 数据
裁剪命令树并做能力拒绝。新增或调整 Profile 只改 JSON，不改执行代码。

边界（§11.5）：本模块只依赖标准库；不 import vswitch / wlan / driver / main，
也不被 ``vrp_cmdtree`` 包内模块 import。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from typing import Any, Dict, Iterable, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
PROFILES_PATH = os.path.join(_HERE, "profiles.json")
MODELS_PATH = os.path.join(_HERE, "..", "vrp_cmdtree", "specs", "models.json")

CAPABILITIES = (
    "vlan", "stp", "ospf", "bgp", "dhcp", "wlan", "ap_management",
    "firewall", "nat", "vxlan", "mpls", "stack",
)
RUNTIME_ADAPTERS = ("host_simulator", "real_image", "container_shell",
                    "non_vrp_adapter")
ROLE_NAMES = ("network-admin", "operator", "guest")
REFERENCE_STATUSES = ("unregistered", "partial", "registered",
                      "not_applicable")
COMMIT_MODES = ("immediate", "candidate_commit")

# 每个 device family 的主 Profile；terminal 另有按型号选择的 PC/STA 两个 Profile。
FAMILY_PROFILES = {
    "s": "s5700",
    "ce": "ce6800",
    "ac": "ac6605",
    "ap": "airengine_9700",
    "usg": "usg6000f",
    "ar": "ar6700",
    "ne": "ne40e",
    "cloud": "cloud",
}


@dataclass
class Profile:
    profile_id: str
    vendor: str
    platform_id: str
    model_id: str
    display_name: str
    family: str
    device_types: List[str]
    reference_versions: List[dict]
    command_families: List[str]
    capabilities: Dict[str, bool]
    interface_naming: dict
    defaults: dict
    runtime_adapter: str
    config_commit_mode: str
    roles: Dict[str, dict]
    rbac_supported: bool
    overrides: List[dict]

    @classmethod
    def from_dict(cls, d: dict) -> "Profile":
        return cls(
            profile_id=str(d.get("profile_id") or ""),
            vendor=str(d.get("vendor") or ""),
            platform_id=str(d.get("platform_id") or ""),
            model_id=str(d.get("model_id") or ""),
            display_name=str(d.get("display_name") or ""),
            family=str(d.get("family") or ""),
            device_types=list(d.get("device_types") or []),
            reference_versions=list(d.get("reference_versions") or []),
            command_families=list(d.get("command_families") or []),
            capabilities=dict(d.get("capabilities") or {}),
            interface_naming=dict(d.get("interface_naming") or {}),
            defaults=dict(d.get("defaults") or {}),
            runtime_adapter=str(d.get("runtime_adapter") or ""),
            config_commit_mode=str(d.get("config_commit_mode") or ""),
            roles=dict(d.get("roles") or {}),
            rbac_supported=bool(d.get("rbac_supported", False)),
            overrides=list(d.get("overrides") or []),
        )

    def with_capability(self, name: str, enabled: bool) -> "Profile":
        """测试/临时调参用：返回只改一个能力开关的 Profile 副本。"""
        if name not in self.capabilities:
            raise KeyError(name)
        caps = dict(self.capabilities)
        caps[name] = bool(enabled)
        return replace(self, capabilities=caps)


@dataclass
class ProfileRegistry:
    profiles: Dict[str, Profile]
    roles: Dict[str, dict]
    capability_paths: Dict[str, List[str]]
    raw: dict
    errors: List[str]

    # ---------- 查询 ----------
    def get(self, profile_id: str) -> Optional[Profile]:
        return self.profiles.get(profile_id or "")

    def all(self) -> List[Profile]:
        return [self.profiles[k] for k in sorted(self.profiles)]

    def for_device_type(self, device_type: str) -> Optional[Profile]:
        dt = (device_type or "").strip().lower()
        for p in self.profiles.values():
            if dt in [str(x).lower() for x in p.device_types]:
                return p
        return None

    def for_family(self, family: str) -> Optional[Profile]:
        fam = (family or "").strip().lower()
        for p in self.profiles.values():
            if p.family == fam and fam != "terminal":
                return p
        # terminal 有 PC / STA 两个变体，默认取 PC
        if fam == "terminal":
            return self.profiles.get("terminal_pc")
        return None

    def for_model(self, model: str) -> Optional[Profile]:
        m = (model or "").strip()
        if not m:
            return None
        low = m.lower()
        for p in self.profiles.values():
            if p.model_id.lower() == low:
                return p
        # PC / STA 共属 terminal 族，按型号前缀细分为两个 Profile
        if low.startswith("sta"):
            return self.profiles.get("terminal_sta")
        if low.startswith("pc-"):
            return self.profiles.get("terminal_pc")
        fam = self._resolve_family(m)
        if fam == "terminal":
            return self.profiles.get("terminal_pc")
        if fam and fam in FAMILY_PROFILES:
            return self.profiles.get(FAMILY_PROFILES[fam])
        return None

    # ---------- 型号映射（只读 specs/models.json，不进 Engine） ----------
    def _models_cfg(self) -> dict:
        global _MODELS_CACHE
        if _MODELS_CACHE is None:
            try:
                with open(MODELS_PATH, encoding="utf-8") as f:
                    _MODELS_CACHE = json.load(f)
            except Exception:
                _MODELS_CACHE = {"exact": {}, "prefix": [], "_palette": {}}
        return _MODELS_CACHE

    def _resolve_family(self, model: str) -> Optional[str]:
        cfg = self._models_cfg()
        m = (model or "").strip()
        if not m:
            return None
        exact = cfg.get("exact") or {}
        for k, v in exact.items():
            if k.lower() == m.lower():
                return v
        palette = cfg.get("_palette") or {}
        for k, v in palette.items():
            if k.lower() == m.lower():
                return v
        low = m.lower()
        for rule in cfg.get("prefix") or []:
            pfx = str(rule.get("prefix") or "").lower()
            if pfx and low.startswith(pfx):
                return rule.get("family")
        return None

    # ---------- 接口命名 ----------
    def interface_name(self, profile: Profile, port: int) -> str:
        n = profile.interface_naming or {}
        pattern = n.get("pattern") or ""
        if not pattern or "{index}" not in pattern:
            raise ValueError("profile %s 没有有效的接口命名规则" % profile.profile_id)
        first = int(n.get("first_index", 0))
        count = int(n.get("count", 0))
        idx = int(port)
        if idx < 0 or idx >= count:
            raise ValueError("接口序号越界：%s/%s（0..%s）" % (
                profile.profile_id, port, count - 1))
        return pattern.replace("{index}", str(first + idx))

    def interface_regex(self, profile: Profile) -> re.Pattern:
        pattern = str((profile.interface_naming or {}).get("pattern") or "")
        if "{index}" not in pattern:
            return re.compile(r"$^")
        return re.compile("^" + re.escape(pattern).replace(r"\{index\}", r"\d+") + "$")

    # ---------- 能力裁剪 ----------
    def disabled_capabilities(self, profile: Profile) -> List[str]:
        return [name for name, on in profile.capabilities.items() if not on]

    def disabled_paths(self, profile: Profile) -> List[Tuple[str, Tuple[str, ...]]]:
        out = []
        for cap in self.disabled_capabilities(profile):
            for path in self.capability_paths.get(cap, ()):
                toks = tuple(str(path).lower().split())
                if toks:
                    out.append((cap, toks))
        return out

    def apply_capabilities(self, tree, profile: Profile) -> List[str]:
        """按 Profile capabilities 原地裁剪命令树，返回被移除的路径。"""
        if tree is None or profile is None:
            return []
        disabled = [toks for _cap, toks in self.disabled_paths(profile)]
        if not disabled:
            return []
        removed: List[str] = []

        def trim(nodes: dict, prefix: List[str]) -> None:
            for key in list(nodes.keys()):
                node = nodes[key]
                path = prefix + [str(key).lower()]
                ptuple = tuple(path)
                if ptuple in disabled:
                    removed.append(" ".join(path))
                    del nodes[key]
                    continue
                trim(node.children, path)

        for view in getattr(tree, "views", {}).values():
            trim(view.nodes, [])
        return removed

    def disabled_capability(self, profile: Profile, line: str) -> Optional[str]:
        """执行/帮助前的能力拒绝判定；命中返回能力名。"""
        if profile is None:
            return None
        toks = [t.lower() for t in (line or "").strip().split()]
        if not toks:
            return None
        def tok_match(user: str, canon: str) -> bool:
            if user == canon:
                return True
            # 允许唯一前缀缩写，但至少 3 个字符，避免 "ip" 误伤 "ips"
            return len(user) >= 3 and canon.startswith(user)

        for cap, dpt in self.disabled_paths(profile):
            if len(dpt) == 1:
                if toks[0] == dpt[0]:
                    return cap
                continue
            n = min(len(toks), len(dpt))
            if n >= 2 and all(tok_match(toks[i], dpt[i]) for i in range(n)):
                return cap
        return None

    # ---------- 角色授权（§3.5；运行时会话暂只消费粗粒度等级） ----------
    def authorize(self, profile: Profile, role: str, privilege: int,
                  command_family: str = "", view: str = "") -> Optional[str]:
        spec = profile.roles.get(role)
        if spec is None:
            return "Error: PERMISSION_DENIED: unknown role '%s'." % role
        need = int(spec.get("level", 15))
        if int(privilege) < need:
            return ("Error: PERMISSION_DENIED: role '%s' requires privilege "
                    "level %d." % (role, need))
        fams = spec.get("command_families") or []
        views = spec.get("views") or []
        if command_family and "*" not in fams and command_family not in fams:
            return ("Error: PERMISSION_DENIED: role '%s' cannot use command "
                    "family '%s'." % (role, command_family))
        if view and "*" not in views and view not in views:
            return ("Error: PERMISSION_DENIED: role '%s' cannot use view '%s'."
                    % (role, view))
        return None

    # ---------- 版本登记 ----------
    def reference_version(self, profile: Profile) -> dict:
        return (profile.reference_versions or [{}])[0]

    def compatibility_cap(self, profile: Profile) -> str:
        """M6 口径：未登记版本（或只有部分参考）上限 C1（§5.5/§2.5）。"""
        ref = self.reference_version(profile)
        status = ref.get("status", "unregistered")
        if status == "registered" and ref.get("version") not in ("", "UNKNOWN"):
            return "C2"
        return "C1"


_MODELS_CACHE = None
_REGISTRY: Optional[ProfileRegistry] = None


def validate_data(data: dict) -> List[str]:
    errors: List[str] = []
    if not isinstance(data, dict):
        return ["profiles.json 顶层必须是对象"]
    if data.get("schema") != 1:
        errors.append("profiles.json schema 必须为 1")
    roles = data.get("roles") or {}
    if not isinstance(roles, dict):
        errors.append("roles 必须是对象")
        roles = {}
    for rn in ROLE_NAMES:
        r = roles.get(rn)
        if not isinstance(r, dict):
            errors.append("roles 缺少 %s" % rn)
            continue
        if not isinstance(r.get("level"), int) or not 0 <= r["level"] <= 15:
            errors.append("roles.%s.level 必须在 0..15" % rn)
        for key in ("command_families", "views"):
            if not isinstance(r.get(key), list) or not r.get(key):
                errors.append("roles.%s.%s 必须是非空列表" % (rn, key))
    caps_cfg = data.get("capability_paths")
    if not isinstance(caps_cfg, dict):
        errors.append("capability_paths 必须是对象")
        caps_cfg = {}
    for c in CAPABILITIES:
        if c not in caps_cfg:
            errors.append("capability_paths 缺少 %s" % c)
        elif not isinstance(caps_cfg[c], list):
            errors.append("capability_paths.%s 必须是列表" % c)
    for c in caps_cfg:
        if c not in CAPABILITIES:
            errors.append("capability_paths 出现未声明能力 %s" % c)
    profiles = data.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        return errors + ["profiles 必须是非空列表"]
    seen_ids = set()
    for i, p in enumerate(profiles):
        tag = "profiles[%d]" % i
        if not isinstance(p, dict):
            errors.append("%s 必须是对象" % tag)
            continue
        pid = p.get("profile_id")
        if not pid:
            errors.append("%s 缺 profile_id" % tag)
        elif pid in seen_ids:
            errors.append("profile_id 重复：%s" % pid)
        else:
            seen_ids.add(pid)
        tag = "profile %s" % (pid or i)
        for key in ("profile_id", "vendor", "platform_id", "model_id",
                    "display_name", "family"):
            if not isinstance(p.get(key), str) or not p.get(key).strip():
                errors.append("%s 缺字段 %s" % (tag, key))
        if not isinstance(p.get("device_types"), list):
            errors.append("%s device_types 必须是列表" % tag)
        if p.get("runtime_adapter") not in RUNTIME_ADAPTERS:
            errors.append("%s runtime_adapter 非法：%r" % (tag, p.get("runtime_adapter")))
        if p.get("config_commit_mode") not in COMMIT_MODES:
            errors.append("%s config_commit_mode 非法" % tag)
        if not isinstance(p.get("rbac_supported"), bool):
            errors.append("%s rbac_supported 必须是布尔值" % tag)
        elif p.get("rbac_supported") is not False:
            errors.append("%s rbac_supported 首期必须为 false（§3.5）" % tag)
        fams = p.get("command_families")
        if not isinstance(fams, list) or not fams:
            errors.append("%s command_families 必须是非空列表" % tag)
        caps = p.get("capabilities")
        if not isinstance(caps, dict):
            errors.append("%s capabilities 必须是对象" % tag)
            caps = {}
        for c in CAPABILITIES:
            if c not in caps:
                errors.append("%s capabilities 缺少 %s" % (tag, c))
            elif not isinstance(caps[c], bool):
                errors.append("%s capabilities.%s 必须是布尔值" % (tag, c))
        for c in caps:
            if c not in CAPABILITIES:
                errors.append("%s capabilities 出现未声明能力 %s" % (tag, c))
        # 接口命名
        n = p.get("interface_naming")
        if not isinstance(n, dict):
            errors.append("%s 缺 interface_naming 对象" % tag)
        else:
            pat = n.get("pattern")
            if not isinstance(pat, str) or "{index}" not in pat:
                errors.append("%s interface_naming.pattern 必须含 {index}" % tag)
            if not isinstance(n.get("prefix"), str) or not n.get("prefix"):
                errors.append("%s interface_naming.prefix 不能为空" % tag)
            if not isinstance(n.get("first_index"), int) or n.get("first_index", -1) < 0:
                errors.append("%s interface_naming.first_index 非法" % tag)
            if not isinstance(n.get("count"), int) or n.get("count", 0) <= 0:
                errors.append("%s interface_naming.count 必须大于 0" % tag)
            if isinstance(pat, str) and isinstance(n.get("prefix"), str) \
                    and n["prefix"] and not pat.startswith(n["prefix"]):
                errors.append("%s interface_naming.pattern 与 prefix 不一致" % tag)
            if not n.get("long_name") or not n.get("abbreviation"):
                errors.append("%s interface_naming 缺 long_name/abbreviation" % tag)
        defaults = p.get("defaults")
        if not isinstance(defaults, dict):
            errors.append("%s 缺 defaults 对象" % tag)
        elif not defaults.get("view"):
            errors.append("%s defaults.view 不能为空" % tag)
        # 版本登记
        refs = p.get("reference_versions")
        if not isinstance(refs, list) or not refs:
            errors.append("%s reference_versions 不能为空（未知也必须显式 UNKNOWN）" % tag)
        else:
            for j, r in enumerate(refs):
                rtag = "%s.reference_versions[%d]" % (tag, j)
                if not isinstance(r, dict):
                    errors.append("%s 必须是对象" % rtag)
                    continue
                if not r.get("model"):
                    errors.append("%s 缺 model" % rtag)
                ver = r.get("version")
                if not isinstance(ver, str) or not ver.strip():
                    errors.append("%s version 不能为空（未知写 UNKNOWN）" % rtag)
                st = r.get("status")
                if st not in REFERENCE_STATUSES:
                    errors.append("%s status 非法：%r" % (rtag, st))
                if not r.get("provenance") or not r.get("evidence"):
                    errors.append("%s 缺 provenance/evidence" % rtag)
                if st in ("unregistered", "not_applicable") and ver != "UNKNOWN":
                    errors.append("%s 未登记/不适用版本必须是 UNKNOWN" % rtag)
                if st in ("partial", "registered") and (ver == "UNKNOWN" or not r.get("evidence")):
                    errors.append("%s 已登记版本必须有版本号与证据" % rtag)
        # 角色定义副本必须与顶层一致
        pr = p.get("roles")
        if not isinstance(pr, dict):
            errors.append("%s 缺 roles" % tag)
        else:
            for rn in ROLE_NAMES:
                if rn not in pr:
                    errors.append("%s roles 缺少 %s" % (tag, rn))
        # overrides
        ovs = p.get("overrides")
        if not isinstance(ovs, list):
            errors.append("%s overrides 必须是列表" % tag)
        else:
            seen_ov = set()
            for j, ov in enumerate(ovs):
                otag = "%s.overrides[%d]" % (tag, j)
                if not isinstance(ov, dict):
                    errors.append("%s 必须是对象" % otag)
                    continue
                for key in ("view", "syntax", "reason", "source", "test_id"):
                    if not isinstance(ov.get(key), str) or not ov.get(key).strip():
                        errors.append("%s 缺字段 %s（override 必须有原因/来源/测试）" % (otag, key))
                if "specs/" not in str(ov.get("source", "")):
                    errors.append("%s.source 必须指向 specs 来源文件" % otag)
                if "::test_" not in str(ov.get("test_id", "")):
                    errors.append("%s.test_id 必须是测试用例 ID" % otag)
                k = (str(ov.get("view", "")).lower(),
                     " ".join(str(ov.get("syntax", "")).lower().split()))
                if k in seen_ov:
                    errors.append("%s override 重复：%s %s" % (otag, k[0], k[1]))
                seen_ov.add(k)
    # 同一个非 terminal 设备族只能有一个主 Profile
    by_family: Dict[str, List[str]] = {}
    for p in profiles:
        if isinstance(p, dict) and p.get("family") != "terminal":
            by_family.setdefault(p.get("family", ""), []).append(p.get("profile_id", ""))
    for fam, ids in by_family.items():
        if fam and len(ids) > 1:
            errors.append("设备族 %s 声明了多个 Profile：%s" % (fam, ", ".join(ids)))
    return errors


def load_registry(path: str = PROFILES_PATH) -> ProfileRegistry:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        data = {"profiles": [], "roles": {}, "capability_paths": {}}
        return ProfileRegistry({}, {}, {}, data, ["无法读取 profiles.json：%s" % e])
    errors = validate_data(data)
    profiles = {}
    for raw in data.get("profiles") or []:
        if not isinstance(raw, dict):
            continue
        p = Profile.from_dict(raw)
        if p.profile_id:
            profiles[p.profile_id] = p
    return ProfileRegistry(
        profiles=profiles,
        roles=dict(data.get("roles") or {}),
        capability_paths={k: list(v) for k, v in (data.get("capability_paths") or {}).items()},
        raw=data,
        errors=errors,
    )


def registry() -> ProfileRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = load_registry()
    return _REGISTRY


def reset_registry(path: str = PROFILES_PATH) -> ProfileRegistry:
    global _REGISTRY, _MODELS_CACHE
    _REGISTRY = load_registry(path)
    _MODELS_CACHE = None
    return _REGISTRY


def profile_for_model(model: str) -> Optional[Profile]:
    return registry().for_model(model)


def profile_for_device_type(device_type: str) -> Optional[Profile]:
    return registry().for_device_type(device_type)


def interface_name(profile: Profile, port: int) -> str:
    return registry().interface_name(profile, port)


def apply_capabilities(tree, profile: Profile) -> List[str]:
    return registry().apply_capabilities(tree, profile)


def disabled_capability(profile: Profile, line: str) -> Optional[str]:
    return registry().disabled_capability(profile, line)
