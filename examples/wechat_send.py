#!/usr/bin/env python3
"""Send a message to a WeChat conversation (default: 文件传输助手 / 你好).

Usage: wechat_send.py [contact] [message]
"""
import os
import re
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "vm-client"))
sys.path.insert(0, ".")
from flaui_session import Timer, call, find, gate, parse_tree, GateFail

CONTACT = sys.argv[1] if len(sys.argv) > 1 else "文件传输助手"
MESSAGE = sys.argv[2] if len(sys.argv) > 2 else "你好"
t = Timer()


def log(label):
    print("[%5.1fs] %s" % (t.mark(label), label), flush=True)


def focused():
    err, text = call("windows_focused_element", {})
    return text


def snap_overlay():
    err, text = call("windows_snapshot", {})
    if err:
        raise GateFail("overlay snapshot failed: %s" % text[:200])
    return parse_tree(text)


def value_of(ref):
    err, got = call("windows_get_value", {"ref": ref})
    m = re.search(r'value:\s*(.*?)\s*readonly:', got, re.S)
    return m.group(1).strip() if m else None


def main():
    call("bridge_activate_window", {"processName": "Weixin"})
    time.sleep(1.0)

    err, text = call("windows_list_windows")
    gate(not err, "list windows")
    wins = []
    for line in text.splitlines():
        parts = line.strip().lstrip("- ").split(": ", 1)
        if len(parts) == 2 and "(" in parts[1]:
            wins.append((parts[0], parts[1].rsplit("(", 1)[1].rstrip(")")))
    main = [h for h, p in wins if p == "Weixin"]
    gate(main, "Weixin main window present (saw %s)" % (wins,))
    handle = main[0]
    log("locked main WeChat window %s by process" % handle)

    err, _ = call("windows_focus", {"handle": handle})
    gate(not err, "focus main window")
    for _ in range(4):
        if ("in window %s" % handle) in focused():
            break
        call("windows_focus", {"handle": handle})
        time.sleep(0.7)
    gate(("in window %s" % handle) in focused(),
         "keyboard focus verified inside WeChat (saw: %s)"
         % focused()[:120])

    call("windows_keys", {"keys": "Escape"})
    time.sleep(0.6)
    err, _ = call("windows_keys", {"keys": "Ctrl+F"})
    gate(not err, "send Ctrl+F")
    time.sleep(1.0)
    foc = focused()
    m = re.search(r'Focused: (w\d+e\d+) \(textbox "搜索"\) in window (%s)\b'
                  % handle, foc)
    gate(m, "focused element is the search box in %s (saw: %s)"
         % (handle, foc[:120]))
    search_ref = m.group(1)
    log("gate passed: search box focused (%s)" % search_ref)

    err, _ = call("windows_fill", {"ref": search_ref, "value": CONTACT})
    gate(not err, "fill contact name")
    gate(value_of(search_ref) == CONTACT,
         "search box value is exactly the contact")
    time.sleep(1.8)

    els = snap_overlay()
    if not find(els, name="搜索网络结果"):
        log("overlay not in snapshot; refocusing and retrying once")
        call("windows_focus", {"handle": handle})
        time.sleep(0.6)
        els = snap_overlay()
    gate(find(els, name="搜索网络结果"),
         "overlay tree visible (sections: %s)"
         % sorted({e.section for e in els if e.section}))
    cands = find(els, name=CONTACT, type_="listitem",
                 section_in={"功能", "联系人", "群聊", "最近使用"})
    if not cands:
        cands = find(els, name=CONTACT, type_="listitem",
                     section_not={"搜索网络结果"})
    gate(cands, "contact result in a non-web section (matches: %s)"
         % [(e.name, e.section, e.ref) for e in els if e.name == CONTACT])
    log("anchored result: %s" % (cands[0],))

    err, text = call("windows_click",
                     {"ref": cands[0].ref, "doubleClick": True})
    gate(not err, "double-click contact result")
    time.sleep(1.2)

    foc = focused()
    m = re.search(r'Focused: (w\d+e\d+) \(textbox "%s"\) in window (%s)\b'
                  % (re.escape(CONTACT), handle), foc)
    gate(m, "chat input focused for %s (saw: %s)" % (CONTACT, foc[:120]))
    input_ref = m.group(1)
    log("gate passed: chat open, input %s focused" % input_ref)

    err, text = call("bridge_paste", {"ref": input_ref, "text": MESSAGE,
                                      "submit": True})
    gate(not err, "bridge_paste send")
    gate("error" not in text.lower(), "paste steps clean: %s" % text[:160])
    time.sleep(0.6)

    gate(value_of(input_ref) == "",
         "input value cleared after send")
    log("DONE (tree-level): sent %r to %s — verify bubble on screenshot"
        % (MESSAGE, CONTACT))


if __name__ == "__main__":
    try:
        main()
    except GateFail as exc:
        print("STOPPED AT GATE: %s" % exc, flush=True)
        sys.exit(3)
