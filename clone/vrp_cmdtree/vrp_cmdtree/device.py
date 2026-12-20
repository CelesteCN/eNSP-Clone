# -*- coding: utf-8 -*-
"""运行时：把一棵命令树绑到一台设备上。

有了命令树，设备就能做到：
  * 打 ? 列出当前位置能敲的全部命令（和真机一个格式）
  * 命令缩写（int g 0/0/1）、歧义提示、^ 定位
  * 视图跳转（system-view / interface ... / return）
  * 没实现的命令照样「语法合法地收下」，只是不模拟协议行为
"""

from typing import Callable, Dict, List, Optional, Tuple

from .model import CommandTree, Node, View, normalize_prompt, HELP_INDENT


def view_shape(key: str) -> str:
    """把视图 key 归到一个「形状」，方便 spec 树（user/system/interface）和 prompt 树互通。"""
    if key.startswith("<"):
        return "user"
    if key == "[*]":
        return "system"
    if key.startswith("[*-"):
        return "interface"
    return key


class VrpDevice:
    def __init__(self, tree: CommandTree, prompt: str = "<R1>", sysname: str = "R1",
                 handlers: Optional[Dict[str, Callable]] = None,
                 unsupported_msg: str = (
                     "Error: NOT_IMPLEMENTED: command '{cmd}' is recognized "
                     "but not implemented in this clone."),
                 stack: Optional[List[str]] = None):
        self.tree = tree
        self.sysname = sysname
        self.prompt = prompt
        self.view_key = normalize_prompt(prompt, sysname)
        self.stack: List[str] = list(stack) if stack else [self.view_key]
        self.handlers: Dict[str, Callable] = dict(handlers or {})
        self.unsupported_msg = unsupported_msg

    # ---------- 视图解析 ----------
    def resolve_view(self, key: str) -> Tuple[Optional[str], Optional[View]]:
        v = self.tree.view(key)
        if v is not None:
            return key, v
        shape = view_shape(key)
        for k, vv in self.tree.views.items():
            if view_shape(k) == shape:
                return k, vv
        # [*-vlan10] 这种：按后缀模糊匹配
        if key.startswith("[*-"):
            suffix = key[3:-1]
            for k, vv in self.tree.views.items():
                if suffix.lower().startswith(k.lower()):
                    return k, vv
        return None, None

    def _render_prompt(self, key: str) -> str:
        if key.startswith("<") or key.startswith("["):
            return key.replace("*", self.sysname)
        shape = key.lower()
        if shape == "user":
            return "<" + self.sysname + ">"
        if shape == "system":
            return "[" + self.sysname + "]"
        if shape == "interface":
            return "[" + self.sysname + "-GigabitEthernet0/0/1]"
        return "[" + self.sysname + "-" + key + "]"

    # ---------- 主入口 ----------
    def handle(self, line: str) -> str:
        raw = (line or "").strip()
        if not raw:
            return ""
        if raw.endswith("?"):
            return self.help(raw[:-1].strip())
        tokens = raw.split()
        if tokens[0].lower() in ("quit", "return", "exit"):
            return self._leave()
        node, err, path = self._walk(tokens)
        if err:
            return err
        if node is None:
            return self._unrecognized(tokens, len(tokens))
        if node.status == "unsupported":
            return ("Error: FEATURE_UNSUPPORTED: command '%s' is not "
                    "supported on this model." % raw)
        if node.status == "syntax-only":
            if (node.children and not node.slots
                    and not getattr(node, "allow_end", False)):
                return ("Error: Incomplete command found at '^' position.\n"
                        + raw + "\n" + " " * len(raw) + "^")
            return self.unsupported_msg.format(cmd=raw)
        if node.enter:
            key, _ = self.resolve_view(node.enter)
            if key:
                self.stack.append(key)
                self.view_key = key
                self.prompt = self._render_prompt(key)
        handler = self._lookup_handler(path, node)
        if handler:
            return handler(self, node, self.canonical_tokens(tokens))
        if node.out:
            return node.out
        if node.enter:
            return ""            # 进入视图本身没有回显，和真机一致
        return self.unsupported_msg.format(cmd=raw)

    def _leave(self) -> str:
        if len(self.stack) > 1:
            self.stack.pop()
            self.view_key = self.stack[-1]
            self.prompt = self._render_prompt(self.view_key)
        return ""

    # ---------- 命令解析 ----------
    def canonical_tokens(self, tokens: List[str]) -> List[str]:
        """把用户输入的缩写关键字还原成树里的规范词，参数位原样保留。

        交给 handler 的 tokens 必须是规范词，旧分发器就不再需要自己维护
        第二份 ``_match`` 缩写表。
        """
        key, view = self.resolve_view(self.view_key)
        if view is None:
            return list(tokens)
        node: Optional[Node] = None
        out: List[str] = []
        for i, tok in enumerate(tokens):
            cand = view.nodes if node is None else node.children
            k = tok.lower()
            if k in cand:
                node = cand[k]
                out.append(node.name)
                continue
            matches = sorted(x for x in cand if x.startswith(k))
            if len(matches) == 1:
                node = cand[matches[0]]
                out.append(node.name)
                continue
            ph = self._placeholder_match(cand, tok)
            if ph is not None:
                out.append(tok)      # 占位节点不是关键字，参数原样保留
                out.extend(tokens[i + 1:])
                return out
            if node is not None and node.slots:
                out.extend(self._canonical_slot(node.slots[0], tokens[i:]))
                return out
            out.extend(tokens[i:])
            return out
        return out

    @staticmethod
    def _canonical_slot(slot, rest):
        """枚举参数位（<access|trunk|hybrid>）也把唯一前缀还原成规范值。"""
        spec = getattr(slot, "spec", "") or ""
        if spec.startswith("<") and ">" in spec:
            body = spec[1:spec.index(">")]
            opts = [x.strip() for x in body.split("|") if x.strip()]
            if len(opts) > 1 and rest:
                low = rest[0].lower()
                hits = [x for x in opts if x.lower().startswith(low)]
                if len(hits) == 1:
                    return [hits[0]] + list(rest[1:])
        return list(rest)

    @staticmethod
    def _placeholder_match(cand, tok: str):
        """执行树里未展开的 <G|E|M>...@ifname 这类占位节点匹配。

        取最长前缀，避免 XGigabitEthernet 被 G 抢走。
        """
        low = (tok or "").lower()
        best = None
        fallback = None
        for key, node in cand.items():
            if not key.startswith("<") or ">" not in key:
                continue
            body = key[1:key.index(">")]
            if "|" in body:
                for value in body.split("|"):
                    v = value.strip().lower()
                    if v and low.startswith(v):
                        if best is None or len(v) > best[0]:
                            best = (len(v), node)
                continue
            # 单个占位符：<1-4094>... / <vlan-id>... / <ip-address>...
            # 这类参数节点在 spec 树里是 placeholder 子节点，没有 slots；
            # 只要 token 像参数值就收下，剩余 token 全部当参数。
            if fallback is None:
                fallback = (0, node)
        return best or fallback

    def _walk(self, tokens: List[str]) -> Tuple[Optional[Node], str, List[str]]:
        """按命令树解析输入，返回 (命中节点, 错误信息, 命中的完整路径)。"""
        key, view = self.resolve_view(self.view_key)
        if view is None:
            return None, "Error: 当前视图没有命令树数据，请先导入该型号的命令树。\n", []
        node: Optional[Node] = None
        path: List[str] = []
        for i, tok in enumerate(tokens):
            cand = view.nodes if node is None else node.children
            k = tok.lower()
            if k in cand:
                node = cand[k]
                path.append(node.name.lower())
                continue
            matches = sorted(x for x in cand if x.startswith(k))
            if len(matches) == 1:
                node = cand[matches[0]]
                path.append(node.name.lower())
                continue
            if len(matches) > 1:
                return None, self._ambiguous(tokens, i, matches), path
            ph = self._placeholder_match(cand, tok)
            if ph is not None:
                node = ph[1]
                path.append(node.name.lower())
                return node, "", path
            if node is not None and node.slots:
                return node, "", path    # 这个 token 落进参数位，命令到此为止
            return None, self._unrecognized(tokens, i), path
        return node, "", path

    def _lookup_handler(self, path: List[str], node: Optional[Node]):
        """按完整命令路径找 handler，找不到就逐级回退（display ap all -> display ap -> display）。"""
        for i in range(len(path), 0, -1):
            fn = self.handlers.get(" ".join(path[:i]))
            if fn:
                return fn
        if node is not None:
            return self.handlers.get(node.handler) or self.handlers.get(node.name)
        return None

    # ---------- ? 帮助 ----------
    def help(self, prefix: str) -> str:
        key, view = self.resolve_view(self.view_key)
        if view is None:
            return ""
        tokens = prefix.split()
        node: Optional[Node] = None
        for i, t in enumerate(tokens[:-1]):
            cand = view.nodes if node is None else node.children
            k = t.lower()
            if k in cand:
                node = cand[k]
                continue
            matches = sorted(x for x in cand if x.startswith(k))
            if len(matches) == 1:
                node = cand[matches[0]]
                continue
            return self._unrecognized(tokens, i)
        last = tokens[-1] if tokens else ""
        # 「完整词 + ?」= 列该词的子命令；「半截词?」= 按前缀过滤
        if node is None:
            exact = view.nodes.get(last.lower()) if last else None
            if exact is not None:
                cands = self._children_of(exact)
            else:
                cands = view.root_candidates(last)
                if not cands:
                    return self._unrecognized(tokens, max(0, len(tokens) - 1))
        else:
            exact = node.children.get(last.lower()) if last else None
            if exact is not None:
                cands = self._children_of(exact)
            else:
                cands = node.candidates(last)
                if not cands:
                    return self._unrecognized(tokens, max(0, len(tokens) - 1))
        target = exact if exact is not None else node
        if target is not None and getattr(target, "allow_end", False) \
                and all(n != "<cr>" for n, _ in cands):
            cands = list(cands) + [("<cr>", "")]
        if not cands:
            return " " * HELP_INDENT + "<cr>"
        return render_candidates(cands)

    def _children_of(self, node: Node) -> List[Tuple[str, str]]:
        """节点的子命令；进入视图的命令，则列出目标视图的命令（和真机一致）。"""
        cands = node.candidates("")
        if cands:
            return cands
        if node.enter:
            key, view = self.resolve_view(node.enter)
            if view is not None:
                return view.root_candidates("")
        return []

    def suggest(self, prefix: str) -> List[str]:
        """Tab 补全：返回最后一个词的候选。

        注意：prefix 以空格结尾时，最后一个词是「已完成的命令」，
        当前待补全的位置是新的空词（例如 "vlan " 应列出 vlan 的子命令，
        而不是把 vlan 自己再补一遍）。
        """
        key, view = self.resolve_view(self.view_key)
        if view is None:
            return []
        raw = prefix or ""
        tokens = raw.split()
        if raw and raw[-1].isspace():
            path_tokens, last = tokens, ""
        else:
            path_tokens, last = tokens[:-1], (tokens[-1] if tokens else "")
        node: Optional[Node] = None
        for t in path_tokens:
            cand = view.nodes if node is None else node.children
            k = t.lower()
            if k in cand:
                node = cand[k]
                continue
            matches = sorted(x for x in cand if x.startswith(k))
            if len(matches) != 1:
                return []
            node = cand[matches[0]]
        cands = view.root_candidates(last) if node is None else node.candidates(last)
        return [c[0] for c in cands]

    # ---------- 错误 ----------
    def _unrecognized(self, tokens: List[str], idx: int) -> str:
        line = " ".join(tokens)
        caret = " " * len(" ".join(tokens[:idx])) + "^"
        return ("Error: Unrecognized command found at '^' position.\n"
                + line + "\n" + caret)

    def _ambiguous(self, tokens: List[str], idx: int, matches: List[str]) -> str:
        line = " ".join(tokens)
        caret = " " * len(" ".join(tokens[:idx])) + "^"
        body = "\n".join("  " + m for m in matches)
        return ("Error: Ambiguous command found at '^' position.\n"
                + line + "\n" + caret + "\n" + body)


def render_candidates(cands: List[Tuple[str, str]]) -> str:
    """VRP 风格的候选列表排版。"""
    from .model import HELP_GAP, HELP_INDENT

    if not cands:
        return ""
    width = max(len(n) for n, _ in cands)
    col = HELP_INDENT + width + HELP_GAP
    lines = []
    for n, h in cands:
        lines.append(" " * HELP_INDENT + n.ljust(col - HELP_INDENT) + (h or ""))
    return "\n".join(lines)
