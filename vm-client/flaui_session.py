#!/usr/bin/env python3
"""Session helpers for FlaUI-MCP work: one process, parsed tree, triple
anchors and verify gates.
"""
import re
import time

from flaui_call import rpc


class GateFail(Exception):
    pass


def call(name, args=None, timeout=120):
    resp = rpc("tools/call", {"name": name, "arguments": args or {}},
               timeout=timeout)
    result = resp.get("result", {})
    texts = [c.get("text", "") for c in result.get("content", [])
             if c.get("type") == "text"]
    return result.get("isError", False), "\n".join(texts)


LINE_RE = re.compile(
    r'^(\s*)- (\S+)(?: "(.*?)")? \[ref=([wm]\d+(?:e\d+)?)\](.*)$')


class El:
    __slots__ = ("depth", "type", "name", "ref", "flags", "section", "idx")

    def __init__(self, depth, type_, name, ref, flags, idx):
        self.depth = depth
        self.type = type_
        self.name = name or ""
        self.ref = ref
        self.flags = flags or ""
        self.section = None
        self.idx = idx

    def __repr__(self):
        return "<%s %r %s sec=%r>" % (self.type, self.name, self.ref,
                                      self.section)


SECTION_NAMES = {
    "搜索网络结果", "功能", "联系人", "群聊", "最近使用", "聊天记录",
    "公众号", "小程序", "朋友圈", "视频号",
}


def parse_tree(text):
    """Parse a windows_snapshot text tree into El objects with sections."""
    els = []
    for line in text.splitlines():
        m = LINE_RE.match(line.rstrip())
        if not m:
            continue
        indent, type_, name, ref, flags = m.groups()
        els.append(El(len(indent) // 2, type_, name, ref, flags, len(els)))
    current = None
    for el in els:
        if el.name in SECTION_NAMES and el.type in ("text", "group",
                                                   "listitem", "header"):
            current = el.name
            el.section = current
        else:
            el.section = current
    return els


def snapshot(handle):
    err, text = call("windows_snapshot", {"handle": handle})
    if err:
        raise GateFail("snapshot failed for %s: %s" % (handle, text[:200]))
    return parse_tree(text), text


def find(els, name=None, type_=None, section_in=None, section_not=None,
         name_prefix=False):
    """Triple-anchor find: name + control type + section context."""
    out = []
    for el in els:
        if type_ is not None and el.type != type_:
            continue
        if name is not None:
            if name_prefix:
                if not el.name.startswith(name):
                    continue
            elif el.name != name:
                continue
        if section_in is not None and el.section not in section_in:
            continue
        if section_not is not None and el.section in section_not:
            continue
        out.append(el)
    return out


def gate(cond, what):
    if not cond:
        raise GateFail("gate failed: %s" % what)
    return True


def selected_ok(inspect_text):
    """Selection gate tolerant of bridge/FlaUI formatting variants."""
    s = inspect_text.replace(" ", "").lower()
    return "isselected=true" in s or "isselected:true" in s


class Timer:
    def __init__(self):
        self.t0 = time.time()
        self.marks = []

    def mark(self, label):
        self.marks.append((label, time.time() - self.t0))
        return self.marks[-1][1]
