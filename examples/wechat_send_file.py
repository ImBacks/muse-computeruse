#!/usr/bin/env python3
"""Send a local file to a WeChat conversation via Explorer copy + paste.

Usage: wechat_send_file.py stage|send <folder> <unique-marker> <name>
"""
import base64
import os
import re
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "vm-client"))
sys.path.insert(0, ".")
from flaui_call import rpc
from flaui_session import (Timer, call, find, gate, parse_tree,
                           selected_ok, GateFail)

FOLDER = sys.argv[2] if len(sys.argv) > 2 else r"C:\Users\<用户名>\Desktop\<文件夹>"
FILE_MARK = sys.argv[3] if len(sys.argv) > 3 else "<文件名中的唯一字串>"
FILE_NAME = sys.argv[4] if len(sys.argv) > 4 else "<完整文件名>"
CONTACT = "文件传输助手"
t = Timer()


def log(label):
    print("[%5.1fs] %s" % (t.mark(label), label), flush=True)


def focused():
    err, text = call("windows_focused_element", {})
    return text


def win_shot(path):
    """Per-window compact screenshot of WeChat, whichever monitor."""
    r = rpc("tools/call", {"name": "bridge_screenshot_compact",
                           "arguments": {"processName": "Weixin",
                                         "quality": 70}})
    for c in r.get("result", {}).get("content", []):
        if c.get("type") == "image":
            open(path, "wb").write(base64.b64decode(c["data"]))
            return path
    raise GateFail("per-window screenshot returned no image")


def input_gate():
    foc = focused()
    return re.search(
        r'Focused: (w\d+e\d+) \(textbox "%s"\) in window (w\d+)\b'
        % re.escape(CONTACT), foc)


def find_file_window():
    """Return (handle, item) of an explorer window listing the target.
    Re-lists windows on every scan so restored handles are never stale."""
    def scan():
        err, text = call("windows_list_windows")
        gate(not err, "list windows")
        wins = []
        for line in text.splitlines():
            parts = line.strip().lstrip("- ").split(": ", 1)
            if len(parts) == 2 and "(" in parts[1]:
                wins.append((parts[0], parts[1].rsplit("(", 1)[1].rstrip(")")))
        for ehandle in [h for h, p in wins if p == "explorer"]:
            call("windows_focus", {"handle": ehandle})
            time.sleep(0.8)
            err, text = call("windows_snapshot", {"handle": ehandle})
            if err:
                continue
            els = parse_tree(text)
            items = [e for e in els if FILE_MARK in e.name
                     and e.type in ("listitem", "treeitem", "dataitem")]
            if items:
                return ehandle, items[0]
        return None, None

    hit = scan()
    if hit[1] is not None:
        return hit
    leaf = FOLDER.rstrip("\\").split("\\")[-1]
    call("bridge_activate_window", {"title": leaf})
    time.sleep(1.2)
    return scan()


def stage():
    ehandle, item = find_file_window()
    if item is None:
        err, txt = call("bridge_open", {"target": FOLDER})
        gate(not err, "bridge_open folder: %s" % txt[:100])
        time.sleep(2.5)
        ehandle, item = find_file_window()
    gate(item is not None, "target file listed in an explorer window")
    log("anchored file item: %s" % (item,))
    err, _ = call("windows_click", {"ref": item.ref})
    gate(not err, "click file item")
    time.sleep(0.4)
    err, ins = call("windows_inspect", {"ref": item.ref})
    gate(selected_ok(ins), "file item selected")
    err, _ = call("windows_keys", {"keys": "Ctrl+C", "ref": item.ref})
    gate(not err, "Ctrl+C the file")
    log("file copied: %s" % FILE_NAME)
    err, txt = call("bridge_activate_window", {"processName": "Weixin"})
    gate(not err, "activate Weixin: %s" % txt[:120])
    time.sleep(1.0)
    m = input_gate()
    if not m:
        p = win_shot("/tmp/wx_nav.jpg")
        raise GateFail("target chat not open after activate; nav shot "
                       "at %s — agent clicks the row visually" % p)
    log("chat input focused: %s" % m.group(1))
    err, _ = call("windows_keys", {"keys": "Ctrl+V", "ref": m.group(1)})
    gate(not err, "Ctrl+V into chat input")
    time.sleep(2.0)
    p = win_shot("/tmp/wx_stage.jpg")
    log("STAGED — screenshot at %s; verify before 'send'" % p)


def send():
    m = input_gate()
    gate(m, "chat input still focused (saw: %s)" % focused()[:120])
    err, _ = call("windows_keys", {"keys": "Enter", "ref": m.group(1)})
    gate(not err, "Enter to send")
    time.sleep(3.5)
    p = win_shot("/tmp/wx_sent.jpg")
    log("SENT — screenshot at %s" % p)


if __name__ == "__main__":
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "send":
            send()
        else:
            stage()
    except GateFail as exc:
        print("STOPPED AT GATE: %s" % exc, flush=True)
        sys.exit(3)
