# -*- coding: utf-8 -*-
"""一行一条的 DSL：手工维护命令。

型号没有镜像、也没法从别的机器采集时，用它补「差异部分」，几十行就能覆盖一个型号。

DSL 语法
--------
    [user]                     声明视图（user / system / interface / 任意名字）
    display ap all             一条命令；尖括号包裹的是参数位
    display ap all   # 说明     行尾 # 后面是该命令的说明文字
    system-view  -> system     执行后进入 system 视图
    vlan <1-4094>              参数位挂在 vlan 关键字上

M2a 新增（只影响用到这些写法的行，已有 spec 行为不变）：
    display widget [detail]            可选关键字组：有没有 detail 都合法
    config mode {fast | safe}          分支互斥组：两个分支二选一
    config {mode fast | mode safe}     多 token 分支同样支持
    vlan <id> [<name>]                 尾部可选参数位

约束：
    * 组不能嵌套；
    * 含参数位的可选组只能放在行尾（否则参数位会吞掉后面的关键字）；
    * 可选组展开上限 64 个变体，防止手滑写出组合爆炸。
"""

import re

from .model import CommandTree, Node, Slot, View


class SpecError(ValueError):
    """spec 语法错误；构建命令树时直接失败，不静默跳过。"""


# <spec> / <spec>@type / <spec>@type+ / <spec>... / <spec>...@type
# Phase 2 的 help profile 才允许省略号；exec profile 保持 Phase 1 行为。
_SLOT_RE = re.compile(
    r"^(<[^>]+>)(?P<dots1>\.\.\.)?"
    r"(?:@(?P<type1>[A-Za-z_][\w:+-]*))?$")
_SLOT_ALT_RE = re.compile(
    r"^(<[^>]+>)(?:@(?P<type2>[A-Za-z_][\w:+-]*))?"
    r"(?P<dots2>\.\.\.)?$")
# <access|trunk|hybrid> 这种枚举：每一项都是普通标识符
_ENUM_WORD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# <1-4094> / <0-4294967295>：数值范围
_RANGE_RE = re.compile(r"^<(\d+)-(\d+)>$")

_MAX_VARIANTS = 64


def split_comment(line: str):
    """拆出行尾注释。井号前面必须是行首或空白，才算注释。"""
    idx = 0
    while True:
        idx = line.find("#", idx)
        if idx < 0:
            return line.strip(), ""
        if idx == 0 or line[idx - 1].isspace():
            return line[:idx].strip(), line[idx + 1:].strip()
        idx += 1


def view_name(line: str):
    """返回视图名；不是视图声明行则返回 None。"""
    s = line.strip()
    if len(s) >= 2 and s[0] == "[" and s[-1] == "]":
        return s[1:-1].strip()
    return None


# ---------------------------------------------------------------- 组语法


def _scan_to(text: str, start: int, close: str) -> int:
    """从 start 起找配对的 close，跳过 <...> 里的尖括号内容。"""
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "<":
            j = text.find(">", i + 1)
            if j < 0:
                return -1
            i = j + 1
            continue
        if ch == close:
            return i
        i += 1
    return -1


def _split_alts(text: str):
    """按顶层 | 切分支；<a|b> 里的竖线不切。"""
    parts, buf, i = [], [], 0
    while i < len(text):
        ch = text[i]
        if ch == "<":
            j = text.find(">", i + 1)
            if j < 0:
                raise SpecError("unclosed <...> in branch group")
            buf.append(text[i:j + 1])
            i = j + 1
            continue
        if ch == "|":
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _word_tokens(text: str):
    """组内只允许关键字与参数位，不允许再嵌套组。"""
    segs = parse_segments(text)
    out = []
    for kind, val in segs:
        if kind != "word":
            raise SpecError("nested groups are not supported")
        out.append(val)
    return out


def parse_segments(line: str):
    """把一行拆成 word / opt(关键字组) / alt(分支组) 三种片段。"""
    items = []
    buf = []
    i = 0

    def flush():
        if buf:
            items.append(("word", "".join(buf)))
            buf.clear()

    while i < len(line):
        ch = line[i]
        if ch in " \t":
            flush()
            i += 1
            continue
        if ch == "<":
            j = line.find(">", i + 1)
            if j < 0:
                raise SpecError("unclosed <...> in %r" % line)
            buf.append(line[i:j + 1])
            i = j + 1
            continue
        if ch in "[{":
            flush()
            close = "]" if ch == "[" else "}"
            j = _scan_to(line, i + 1, close)
            if j < 0:
                raise SpecError("unclosed %r group in %r" % (ch, line))
            inner = line[i + 1:j]
            if any(c in inner for c in "[]{}"):
                raise SpecError("nested groups are not supported: %r" % line)
            if ch == "[":
                toks = _word_tokens(inner)
                if not toks:
                    raise SpecError("empty optional group: %r" % line)
                items.append(("opt", toks))
            else:
                alts = [_word_tokens(x) for x in _split_alts(inner)]
                alts = [a for a in alts if a]
                if len(alts) < 2:
                    raise SpecError("branch group needs >= 2 alternatives: %r"
                                    % line)
                items.append(("alt", alts))
            i = j + 1
            continue
        if ch in "]}":
            raise SpecError("unbalanced %r in %r" % (ch, line))
        buf.append(ch)
        i += 1
    flush()
    return items


def _group_has_slot(tokens) -> bool:
    return any(parse_slot_token(t, allow_ellipsis=True) is not None
               for t in tokens)


def expand_segments(items, limit: int = _MAX_VARIANTS):
    """展开组，返回 [(tokens, tail_optional_prefix)]。

    tail_optional_prefix 非 None 表示该行末尾是「含参数位的可选组」，
    它的值是可选项开始前的前缀长度（用于给父节点打 allow_end）。
    """
    states = [([], None)]
    for idx, (kind, val) in enumerate(items):
        if kind == "word":
            states = [(t + [val], p) for t, p in states]
        elif kind == "opt":
            if _group_has_slot(val):
                if idx != len(items) - 1:
                    raise SpecError(
                        "optional group with a slot must be last: %r" % (val,))
                states = [(t + list(val), len(t)) for t, p in states]
            else:
                states = ([(t + list(val), p) for t, p in states]
                          + [(list(t), p) for t, p in states])
        else:
            states = [(t + list(alt), p)
                      for t, p in states for alt in val]
        if len(states) > limit:
            raise SpecError("group expansion exceeds %d variants" % limit)
    return states


# ---------------------------------------------------------------- 解析


def parse_spec(text: str, model: str = "", version: str = "",
               profile: str = "exec") -> CommandTree:
    """profile="exec" 保持旧行为；profile="help" 才解析 <spec>... 和组语法。"""
    if profile not in ("exec", "help"):
        raise ValueError(f"unknown spec profile: {profile}")
    tree = CommandTree(model=model, version=version)
    view = None
    for lineno, raw in enumerate((text or "").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        vname = view_name(line)
        if vname is not None:
            view = tree.views.get(vname)
            if view is None:
                view = View(key=vname, prompt=vname)
                tree.add_view(view)
            continue
        if view is None:
            view = View(key="user", prompt="user")
            tree.add_view(view)

        body, help_text = split_comment(line)
        if not body:
            continue

        enter = ""
        if "->" in body:
            left, right = body.rsplit("->", 1)
            enter = right.strip()
            body = left.strip()

        try:
            segments = parse_segments(body)
            variants = expand_segments(segments)
        except SpecError as e:
            raise SpecError("line %d: %s" % (lineno, e)) from e

        built = []
        for tokens, tail_prefix in variants:
            if not tokens and tail_prefix is None:
                continue
            last = _add_command(view, tokens, help_text, enter, profile)
            built.append((tokens, last, tail_prefix))

        # 可选组展开后，短变体本身也是合法命令：给它的末节点打 allow_end
        for i, (tokens, node, tail) in enumerate(built):
            if node is None:
                continue
            for j, (other, _, _) in enumerate(built):
                if i == j or len(tokens) >= len(other):
                    continue
                if _is_prefix(tokens, other):
                    node.allow_end = True
                    break
            if tail is not None:
                parent = _node_at(view, tokens, tail)
                if parent is not None:
                    parent.allow_end = True
                # 组里的参数位是可选值
                if node.slots:
                    node.slots[-1].optional = True
    return tree


def _is_prefix(short, long) -> bool:
    return all(a.lower() == b.lower() for a, b in zip(short, long))


def _node_at(view: View, tokens, count: int):
    node = None
    for tok in tokens[:count]:
        children = view.nodes if node is None else node.children
        node = children.get(tok.lower())
        if node is None:
            return None
    return node


def _add_command(view: View, tokens, help_text: str, enter: str,
                 profile: str):
    """把一条展开后的 token 链加进视图，返回最后一个关键字节点。"""
    node = None
    chain = []
    for idx, t in enumerate(tokens):
        # help profile 里 <a|b|c> 是关键字选择（真机 ? 逐条列出、Tab 能补全），
        # 展开成子关键字；exec profile 保持参数位，执行链一个字节不改
        if profile == "help" and idx == len(tokens) - 1:
            enum = parse_enum_token(t)
            if enum:
                for word in enum:
                    _add_enum_child(view, node, word, help_text)
                break
        slot = parse_slot_token(t, allow_ellipsis=(profile == "help"))
        if slot is not None:
            # 参数位归到它前面的那个关键字上
            if node is not None:
                _add_slot(node, slot, help_text if t is tokens[-1] else "")
            continue
        key = t.lower()
        if node is None:
            n = view.nodes.get(key)
            if n is None:
                n = Node(name=t)
                view.nodes[key] = n
        else:
            n = node.children.get(key)
            if n is None:
                n = Node(name=t)
                node.children[key] = n
        node = n
        chain.append(n)
    if node is not None:
        # 行尾注释补给整条路径上的关键字：Tab / ? 列表里不留空白说明
        if help_text:
            for n in chain:
                if not n.help:
                    n.help = help_text
        if enter:
            node.enter = enter
    return node


def parse_enum_token(token: str):
    """``<a|b|c>``（每项都是普通标识符）返回选项元组，否则 None。

    ``<1-4094>`` / ``<ip-address>`` / ``<vlan-id>...`` 这类参数位不算枚举；
    ``<lacp|manual load-balance>`` 这种带空格的残缺写法也不碰。
    """
    if not (token.startswith("<") and token.endswith(">")):
        return None
    body = token[1:-1]
    if "|" not in body or "@" in body or "..." in body:
        return None
    parts = tuple(p.strip() for p in body.split("|"))
    if not all(_ENUM_WORD_RE.match(p) for p in parts):
        return None
    return parts


def _add_enum_child(view: View, node, word: str, help_text: str) -> None:
    """把枚举的一项加成关键字子节点；status=inherit 让状态跟随父节点。"""
    children = view.nodes if node is None else node.children
    n = children.get(word.lower())
    if n is None:
        n = Node(name=word, status="inherit")
        children[word.lower()] = n
    if help_text and not n.help:
        n.help = help_text


def parse_slot_token(token: str, allow_ellipsis: bool = False):
    """把参数位 token 解析成 Slot；否则返回 None。

    ``allow_ellipsis=False`` 时，``<spec>...`` 仍按旧行为留给关键字节点，
    保证执行树/旧路径不变；help profile 才打开省略号解析。
    """
    m = _SLOT_RE.match(token) or _SLOT_ALT_RE.match(token)
    if not m:
        return None
    dots = bool(m.groupdict().get("dots1") or m.groupdict().get("dots2"))
    typ = m.groupdict().get("type1") or m.groupdict().get("type2") or "text"
    if dots and not allow_ellipsis:
        return None
    repeat = typ.endswith("+")
    if repeat:
        typ = typ[:-1] or "text"
    spec = m.group(1) + ("..." if dots else "")
    lo = hi = None
    rm = _RANGE_RE.match(m.group(1))
    if rm:
        lo, hi = int(rm.group(1)), int(rm.group(2))
    return Slot(spec=spec, type=typ, repeat=repeat, min=lo, max=hi)


def _add_slot(node: Node, slot: Slot, help_text: str) -> None:
    """加参数位；同一个 spec 只留一个，优先保留有类型的变体。

    Phase 1 的 spec 里同一个参数可能在多行里出现（有的带 @type，有的没带），
    不能因为类型不同就生成两个参数位。两边类型都非 text 且不同属于数据冲突，
    先保留第一个，Phase 2 的构建校验再报错。
    """
    for s in node.slots:
        if s.spec == slot.spec:
            if s.type == "text" and slot.type != "text":
                s.type = slot.type
            if slot.repeat:
                s.repeat = True
            if slot.optional:
                s.optional = True
            if s.min is None and slot.min is not None:
                s.min, s.max = slot.min, slot.max
            if help_text and not s.help:
                s.help = help_text
            return
    slot.help = help_text
    node.slots.append(slot)
