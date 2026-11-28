#!/usr/bin/env python3
"""FlaUI-MCP stdio -> HTTP bridge (v2.1 - Multi-Monitor & In-Place Restore).

Runs in the user's interactive Windows session (via the "flaui-mcp-bridge"
logon scheduled task), hosts FlaUI.Mcp.exe as a stdio MCP child process,
performs the MCP initialize handshake once, and re-exposes the session as
JSON-RPC-over-HTTP on 127.0.0.1:8100.

100% backwards-compatible with v1/v2.0 clients (flaui_call.py):
- GET  /health  no key; returns {"ok": true, "ready": bool, ...}.
- POST /rpc     header X-Bridge-Key must match bridge_key.txt; body is one
                JSON-RPC message; reply is that message's response.

v2.1 enhancements (Python 3.12 stdlib only, zero external packages):
- Injects 7 high-leverage virtual MCP tools into tools/list & tools/call:
  1. bridge_windows            : multi-monitor layout (DPI/rects) + all windows with monitor index,
                                 minimized/normal/maximized state, process, and mapped FlaUI handle
  2. bridge_activate_window    : find existing window across ALL monitors (including minimized/tray
                                 & multi-process apps like Weixin.exe), restore IN-PLACE on its
                                 original monitor (never drags Monitor 2 apps to Monitor 1 by default),
                                 focus reliably, and return its ready FlaUI handle
  3. bridge_find_elements      : prune/search windows_snapshot tree locally (80-95% noise reduction)
  4. bridge_open               : instant ShellExecuteW launch with reuseExisting=true anti-duplicate guard
  5. bridge_paste              : IME-safe 1-call clipboard paste (+ optional click/selectAll/submit)
  6. bridge_screenshot_compact : GDI+ resized JPEG fallback supporting monitor=1|2|"all", region,
                                 or direct per-window crop (title/processName) on ANY monitor
  7. bridge_click_xy           : HiDPI + mixed-DPI multi-monitor verified SendInput coordinate click
- Transparent filter params on windows_snapshot (query, roles, maxDepth, interactiveOnly, maxResults).
- Structured thread-safe logging in bridge.log (tool name + duration_ms + errors, never payloads),
  5 MB auto-rotation, timeout auto-recovery, and clean disconnect handling.
"""
import base64
import ctypes
from ctypes import wintypes
import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BRIDGE_VERSION = "2.1"
HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.join(HERE, "FlaUI.Mcp.exe")
KEY_FILE = os.path.join(HERE, "bridge_key.txt")
LOG_FILE = os.path.join(HERE, "bridge.log")
LOG_MAX_BYTES = 5 * 1024 * 1024
PORT = 8100
DEFAULT_RPC_TIMEOUT = 90

LOG_LOCK = threading.Lock()
INTERNAL_ID_LOCK = threading.Lock()
INTERNAL_ID_SEQ = 0

INTERACTIVE_ROLES = {
    "button", "textbox", "edit", "combobox", "checkbox", "radio", "radiobutton",
    "menuitem", "tab", "tabitem", "listitem", "treeitem", "hyperlink", "link",
    "slider", "spinner", "toggle", "switch", "searchbox", "document",
    "datagrid", "dataitem", "cell", "headeritem", "splitbutton", "thumb",
}

APP_ALIASES = [
    {"wechat", "weixin", "微信"},
    {"qq", "tim"},
    {"feishu", "lark", "飞书"},
    {"dingtalk", "钉钉"},
    {"chrome", "google chrome"},
    {"msedge", "edge", "microsoft edge"},
    {"code", "vscode", "visual studio code"},
    {"explorer", "文件资源管理器", "file explorer"},
    {"cloudmusic", "网易云音乐"},
    {"wps", "wps office"},
    {"notepad", "记事本"},
    {"calculator", "calc", "计算器"},
]

IGNORED_WINDOW_CLASSES = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow", "DummyDWMListenerWindow", "EdgeUiInputTopWndClass",
    "IME", "MSCTFIME UI",
}

IGNORED_WINDOW_TITLES = {
    "WxTrayIconMessageWindow", "Default IME", "MSCTFIME UI", "EVR Fullscreen Window",
}

NODE_LINE_RE = re.compile(
    r'^(?P<indent>\s*)-\s+(?P<role>[A-Za-z0-9_.-]+)(?:\s+"(?P<name>(?:\\.|[^"\\])*)")?(?P<rest>.*)$'
)
REF_RE = re.compile(r'\[ref=([A-Za-z0-9_-]+)\]')
FLAUI_WIN_LINE_RE = re.compile(r'^\s*-\s+(w\d+):\s+"(.*)"\s+\(([^)]+)\)\s*$')


# ---------------------------------------------------------------------------
# Logging, Key & Alias Helpers
# ---------------------------------------------------------------------------

def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    with LOG_LOCK:
        try:
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
                rotated = LOG_FILE + ".1"
                try:
                    if os.path.exists(rotated):
                        os.remove(rotated)
                    os.replace(LOG_FILE, rotated)
                except OSError:
                    pass
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def load_key():
    try:
        with open(KEY_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def next_internal_id():
    global INTERNAL_ID_SEQ
    with INTERNAL_ID_LOCK:
        INTERNAL_ID_SEQ += 1
        return "__bridge_int_%d__" % INTERNAL_ID_SEQ


def expand_aliases(term):
    t = (term or "").strip().lower()
    if t.endswith(".exe"):
        t = t[:-4]
    if not t:
        return set()
    out = {t}
    for grp in APP_ALIASES:
        if t in grp or any(t in g or g in t for g in grp if len(g) >= 2):
            out.update(grp)
    return out


# ---------------------------------------------------------------------------
# Win32 / Multi-Monitor / Window Management Helpers (64-bit safe ctypes)
# ---------------------------------------------------------------------------

class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("showCmd", ctypes.c_uint32),
        ("ptMinPosition", POINT),
        ("ptMaxPosition", POINT),
        ("rcNormalPosition", RECT),
    ]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


def enable_dpi_awareness():
    """Switch to Per-Monitor DPI Aware v2 so multi-monitor rects, capture & clicks use physical pixels."""
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def enum_monitors():
    """Return all monitors: Monitor 1 is Primary, then remaining left-to-right."""
    user32 = ctypes.windll.user32
    shcore = ctypes.windll.shcore
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL

    raw = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM
    )

    def _cb(hmon, _hdc, _lprect, _lparam):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return True
        dx = ctypes.c_uint(0)
        dy = ctypes.c_uint(0)
        try:
            shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))
        except Exception:
            pass
        rm = mi.rcMonitor
        rw = mi.rcWork
        raw.append({
            "hmonitor": int(hmon),
            "device": mi.szDevice,
            "primary": bool(mi.dwFlags & 1),
            "rect": [rm.left, rm.top, rm.right, rm.bottom],
            "workArea": [rw.left, rw.top, rw.right, rw.bottom],
            "size": "%dx%d" % (rm.right - rm.left, rm.bottom - rm.top),
            "dpi": int(dx.value or 96),
            "scale": "%d%%" % round((dx.value or 96) / 96.0 * 100),
        })
        return True

    user32.EnumDisplayMonitors(0, 0, MONITORENUMPROC(_cb), 0)
    raw.sort(key=lambda m: (0 if m["primary"] else 1, m["rect"][0], m["rect"][1]))
    for idx, m in enumerate(raw, start=1):
        m["index"] = idx
    return raw


def _monitor_index_for_rect(rect_list, monitors):
    user32 = ctypes.windll.user32
    user32.MonitorFromRect.argtypes = [ctypes.POINTER(RECT), wintypes.DWORD]
    user32.MonitorFromRect.restype = wintypes.HMONITOR
    r = RECT(rect_list[0], rect_list[1], rect_list[2], rect_list[3])
    hmon = user32.MonitorFromRect(ctypes.byref(r), 2)  # MONITOR_DEFAULTTONEAREST
    if hmon:
        for m in monitors:
            if m["hmonitor"] == int(hmon):
                return m["index"]
    # Fallback by center point
    cx = (rect_list[0] + rect_list[2]) // 2
    cy = (rect_list[1] + rect_list[3]) // 2
    for m in monitors:
        l, t, ri, b = m["rect"]
        if l <= cx < ri and t <= cy < b:
            return m["index"]
    return 1


def _get_process_name(pid):
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = wintypes.DWORD(520)
        buf = ctypes.create_unicode_buffer(520)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            base = os.path.basename(buf.value)
            return base[:-4] if base.lower().endswith(".exe") else base
        return ""
    finally:
        kernel32.CloseHandle(h)


def get_window_title(hwnd):
    user32 = ctypes.windll.user32
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_window_class(hwnd):
    user32 = ctypes.windll.user32
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    buf = ctypes.create_unicode_buffer(256)
    n = user32.GetClassNameW(hwnd, buf, 256)
    return buf.value[:n] if n > 0 else ""


def get_foreground_window_title():
    try:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
        return get_window_title(hwnd) if hwnd else ""
    except Exception:
        return ""


def enum_windows_rich(include_hidden=False, monitors=None):
    """Enumerate top-level windows across ALL monitors with exact monitor index & minimized state."""
    if monitors is None:
        monitors = enum_monitors()

    user32 = ctypes.windll.user32
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
    user32.GetWindowPlacement.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
    user32.GetWindow.restype = wintypes.HWND

    pid_cache = {}
    results = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        visible = bool(user32.IsWindowVisible(hwnd))
        if not visible and not include_hidden:
            return True
        cls = get_window_class(hwnd)
        if cls in IGNORED_WINDOW_CLASSES:
            return True
        title = get_window_title(hwnd).strip()
        if title in IGNORED_WINDOW_TITLES:
            return True
        if not title and not include_hidden:
            return True

        # Skip pure tool/owned popups unless hidden-search requested
        ex_style = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        owner = user32.GetWindow(hwnd, 4)  # GW_OWNER
        if not include_hidden and (ex_style & 0x00000080):  # WS_EX_TOOLWINDOW
            return True

        minimized = bool(user32.IsIconic(hwnd))
        maximized = bool(user32.IsZoomed(hwnd))
        wp = WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        has_wp = bool(user32.GetWindowPlacement(hwnd, ctypes.byref(wp)))
        rc = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rc))

        if minimized and has_wp:
            nr = wp.rcNormalPosition
            rect_list = [nr.left, nr.top, nr.right, nr.bottom]
        elif (rc.right - rc.left) > 0 and (rc.bottom - rc.top) > 0:
            rect_list = [rc.left, rc.top, rc.right, rc.bottom]
        elif has_wp:
            nr = wp.rcNormalPosition
            rect_list = [nr.left, nr.top, nr.right, nr.bottom]
        else:
            rect_list = [rc.left, rc.top, rc.right, rc.bottom]

        w = rect_list[2] - rect_list[0]
        h = rect_list[3] - rect_list[1]
        if not include_hidden and (w < 40 or h < 40):
            return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_i = int(pid.value)
        if pid_i not in pid_cache:
            pid_cache[pid_i] = _get_process_name(pid_i)
        proc_name = pid_cache[pid_i]

        mon_idx = _monitor_index_for_rect(rect_list, monitors)
        if not visible:
            state = "hidden"
        elif minimized:
            state = "minimized"
        elif maximized:
            state = "maximized"
        else:
            state = "normal"

        results.append({
            "hwnd": int(hwnd),
            "pid": pid_i,
            "process": proc_name,
            "title": title,
            "class": cls,
            "visible": visible,
            "state": state,
            "monitor": mon_idx,
            "rect": rect_list,
            "area": max(0, w) * max(0, h),
            "hasOwner": bool(owner),
            "isToolWindow": bool(ex_style & 0x00000080),
        })
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def parse_flaui_window_list(text):
    """Parse FlaUI windows_list_windows text into list of {handle, title, process}."""
    parsed = []
    for line in (text or "").splitlines():
        m = FLAUI_WIN_LINE_RE.match(line)
        if m:
            parsed.append({
                "handle": m.group(1),
                "title": m.group(2),
                "process": m.group(3),
            })
    return parsed


def match_flaui_handle(win_info, flaui_windows):
    """Map a visible/minimized Win32 window record to its FlaUI handle (w1, w2, ...)."""
    if not win_info.get("visible"):
        return None
    title_l = (win_info.get("title") or "").lower()
    proc_l = (win_info.get("process") or "").lower()
    # Exact title + process match first
    for fw in flaui_windows:
        if fw["title"].lower() == title_l and fw["process"].lower() == proc_l:
            return fw["handle"]
    # Prefix/truncated title + process match (FlaUI may truncate long titles with ...)
    for fw in flaui_windows:
        ft = fw["title"].lower().rstrip(".")
        if fw["process"].lower() == proc_l and ft and (title_l.startswith(ft) or ft in title_l):
            return fw["handle"]
    # Process-only match if unique in FlaUI list
    same_proc = [fw for fw in flaui_windows if fw["process"].lower() == proc_l]
    if len(same_proc) == 1:
        return same_proc[0]["handle"]
    return None


def find_best_matching_window(windows, title=None, process_name=None):
    """Score and return the best matching window (preferring visible/minimized main windows over tiny helpers)."""
    title_aliases = expand_aliases(title) if title else set()
    proc_aliases = expand_aliases(process_name) if process_name else set()
    all_terms = title_aliases | proc_aliases
    if not all_terms:
        return None

    scored = []
    wants_ime = any(k in ((title or "") + " " + (process_name or "")).lower() for k in ("输入法", "wetype", "ime"))
    for w in windows:
        wt = (w["title"] or "").lower()
        wp = (w["process"] or "").lower()
        if not wants_ime and ("wetype" in wp or "输入法" in wt):
            continue
        score = 0

        if proc_aliases:
            if wp in proc_aliases:
                score += 60
            elif any(a in wp for a in proc_aliases if len(a) >= 2):
                score += 35
            elif any(a in wt for a in proc_aliases if len(a) >= 2):
                score += 25
            else:
                continue

        if title_aliases:
            if wt in title_aliases:
                score += 60
            elif any(a in wt for a in title_aliases if len(a) >= 2):
                score += 40
            elif any(a in wp for a in title_aliases if len(a) >= 2):
                score += 20
            else:
                continue

        # Strong preference for genuine top-level main windows over tiny hidden helper windows
        if w["visible"]:
            score += 30
        if w["state"] in ("normal", "maximized"):
            score += 15
        elif w["state"] == "minimized":
            score += 12
        if w["title"]:
            score += 20
        if not w["hasOwner"]:
            score += 15
        if not w["isToolWindow"]:
            score += 15
        if w["area"] >= 100000:
            score += 20
        elif w["area"] >= 10000:
            score += 10
        elif w["area"] == 0:
            score -= 30

        scored.append((score, w["area"], w))

    if not scored:
        return None
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return scored[0][2]


def focus_hwnd_in_place(hwnd, move_to_monitor=None, monitors=None):
    """Restore (if minimized/hidden) and bring hwnd to foreground WITHOUT moving it off its current monitor."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    h = wintypes.HWND(hwnd)
    if not user32.IsWindowVisible(h):
        user32.ShowWindow(h, 5)  # SW_SHOW
    if user32.IsIconic(h):
        user32.ShowWindow(h, 9)  # SW_RESTORE (restores to original monitor!)
        time.sleep(0.15)

    # Only move monitor if explicitly requested by caller (default None = stay IN-PLACE on Monitor 2!)
    if move_to_monitor is not None:
        if monitors is None:
            monitors = enum_monitors()
        target_mon = next((m for m in monitors if m["index"] == int(move_to_monitor)), None)
        if target_mon:
            rc = RECT()
            user32.GetWindowRect(h, ctypes.byref(rc))
            ww = max(400, rc.right - rc.left)
            wh = max(300, rc.bottom - rc.top)
            wl, wt, wr, wb = target_mon["workArea"]
            ww = min(ww, wr - wl)
            wh = min(wh, wb - wt)
            nx = wl + max(0, (wr - wl - ww) // 2)
            ny = wt + max(0, (wb - wt - wh) // 2)
            user32.SetWindowPos(h, 0, nx, ny, ww, wh, 0x0040)  # SWP_SHOWWINDOW
            time.sleep(0.08)

    # Reliable foreground focus via AttachThreadInput
    fg = user32.GetForegroundWindow()
    my_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached_fg = False
    try:
        if fg_tid and fg_tid != my_tid:
            attached_fg = bool(user32.AttachThreadInput(my_tid, fg_tid, True))
        user32.BringWindowToTop(h)
        user32.SetForegroundWindow(h)
    finally:
        if attached_fg:
            user32.AttachThreadInput(my_tid, fg_tid, False)
    time.sleep(0.12)


def try_wake_from_tray(terms):
    """Attempt to wake a tray-hidden app (e.g. Weixin/WeChat) by clicking its system tray icon."""
    tl_resp = CHILD.request({
        "jsonrpc": "2.0",
        "id": next_internal_id(),
        "method": "tools/call",
        "params": {"name": "windows_tray_list", "arguments": {"includeOverflow": True}},
    }, timeout=15)
    ttext = extract_first_text(tl_resp) or ""
    if not ttext:
        return None
    for line in ttext.splitlines():
        ll = line.lower()
        if any(tok in ll for tok in terms if len(tok) >= 2):
            m = REF_RE.search(line)
            if not m:
                m = re.search(r'\b(t\d+|tray\d+|e\d+)\b', line)
            if m:
                ref = m.group(1)
                CHILD.request({
                    "jsonrpc": "2.0",
                    "id": next_internal_id(),
                    "method": "tools/call",
                    "params": {"name": "windows_tray_invoke", "arguments": {"ref": ref, "button": "left"}},
                }, timeout=15)
                time.sleep(0.45)
                return ref
    return None


def shell_open_target(target, args=None):
    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.argtypes = [
        wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    ret = shell32.ShellExecuteW(None, "open", target, args if args else None, None, 1)
    code = int(ret or 0)
    if code <= 32:
        raise OSError("ShellExecuteW failed with code %d for target %r" % (code, target))
    return code


# ---------------------------------------------------------------------------
# GDI+ Compact Screenshot & Verified Cross-Monitor SendInput
# ---------------------------------------------------------------------------

class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", ctypes.c_uint32),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", ctypes.c_int32),
        ("SuppressExternalCodecs", ctypes.c_int32),
    ]


class EncoderParameter(ctypes.Structure):
    _fields_ = [
        ("Guid", GUID),
        ("NumberOfValues", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("Value", ctypes.c_void_p),
    ]


class EncoderParameters(ctypes.Structure):
    _fields_ = [
        ("Count", ctypes.c_uint32),
        ("Parameter", EncoderParameter * 1),
    ]


JPEG_CLSID = GUID(
    0x557CF401, 0x1A04, 0x11D3,
    (ctypes.c_ubyte * 8)(0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E),
)
ENCODER_QUALITY_GUID = GUID(
    0x1D5BE4B5, 0xFA4A, 0x452D,
    (ctypes.c_ubyte * 8)(0x9C, 0xDD, 0x5D, 0xB3, 0x51, 0x05, 0xE7, 0xEB),
)

GDIPLUS_LOCK = threading.Lock()
GDIPLUS_TOKEN = None
LAST_CAPTURE_META_LOCK = threading.Lock()
LAST_CAPTURE_META = None


def _ensure_gdiplus():
    global GDIPLUS_TOKEN
    if GDIPLUS_TOKEN is not None:
        return ctypes.windll.gdiplus
    gdip = ctypes.windll.gdiplus
    gdip.GdiplusStartup.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(GdiplusStartupInput), ctypes.c_void_p]
    gdip.GdiplusStartup.restype = ctypes.c_int
    gdip.GdipCreateBitmapFromHBITMAP.argtypes = [wintypes.HBITMAP, wintypes.HPALETTE, ctypes.POINTER(ctypes.c_void_p)]
    gdip.GdipCreateBitmapFromHBITMAP.restype = ctypes.c_int
    gdip.GdipCreateBitmapFromScan0.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    gdip.GdipCreateBitmapFromScan0.restype = ctypes.c_int
    gdip.GdipGetImageGraphicsContext.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    gdip.GdipGetImageGraphicsContext.restype = ctypes.c_int
    gdip.GdipSetInterpolationMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdip.GdipSetInterpolationMode.restype = ctypes.c_int
    gdip.GdipDrawImageRectI.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdip.GdipDrawImageRectI.restype = ctypes.c_int
    gdip.GdipSaveImageToFile.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(GUID), ctypes.POINTER(EncoderParameters)]
    gdip.GdipSaveImageToFile.restype = ctypes.c_int
    gdip.GdipDeleteGraphics.argtypes = [ctypes.c_void_p]
    gdip.GdipDeleteGraphics.restype = ctypes.c_int
    gdip.GdipDisposeImage.argtypes = [ctypes.c_void_p]
    gdip.GdipDisposeImage.restype = ctypes.c_int

    token = ctypes.c_void_p()
    startup_in = GdiplusStartupInput(1, None, 0, 0)
    status = gdip.GdiplusStartup(ctypes.byref(token), ctypes.byref(startup_in), None)
    if status != 0:
        raise RuntimeError("GdiplusStartup failed with status %d" % status)
    GDIPLUS_TOKEN = token
    return gdip


def capture_compact_jpeg(max_width=1280, quality=65, region=None, monitor=None, title=None, process_name=None):
    """Capture monitor (1/2/'all'), explicit region, or a specific window on ANY monitor as compressed JPEG."""
    global LAST_CAPTURE_META
    max_width = max(320, min(2560, int(max_width)))
    quality = max(20, min(95, int(quality)))

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, ctypes.c_void_p]
    gdi32.SelectObject.restype = ctypes.c_void_p
    gdi32.BitBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_uint32,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL

    monitors = enum_monitors()
    phys_w = user32.GetSystemMetrics(0)
    phys_h = user32.GetSystemMetrics(1)
    vx = user32.GetSystemMetrics(76)
    vy = user32.GetSystemMetrics(77)
    vw = user32.GetSystemMetrics(78) or phys_w
    vh = user32.GetSystemMetrics(79) or phys_h

    capture_source = "monitor:1"
    matched_win = None

    if isinstance(region, dict):
        src_x = int(region.get("x", 0))
        src_y = int(region.get("y", 0))
        src_w = max(16, int(region.get("width", phys_w)))
        src_h = max(16, int(region.get("height", phys_h)))
        capture_source = "region"
    elif title or process_name:
        wins = enum_windows_rich(include_hidden=False, monitors=monitors)
        matched_win = find_best_matching_window(wins, title=title, process_name=process_name)
        if not matched_win:
            raise ValueError("No visible window matched title=%r processName=%r (call bridge_activate_window first if minimized/tray)" % (title, process_name))
        if matched_win["state"] == "minimized":
            raise ValueError("Matched window %r is minimized on monitor %d; call bridge_activate_window first" % (matched_win["title"], matched_win["monitor"]))
        l, t, r, b = matched_win["rect"]
        # Clamp strictly inside virtual screen bounds
        l = max(vx, min(vx + vw - 16, l))
        t = max(vy, min(vy + vh - 16, t))
        r = max(l + 16, min(vx + vw, r))
        b = max(t + 16, min(vy + vh, b))
        src_x, src_y, src_w, src_h = l, t, r - l, b - t
        capture_source = "window:%s@monitor:%d" % (matched_win["process"], matched_win["monitor"])
    elif monitor is not None:
        if isinstance(monitor, str) and monitor.strip().lower() == "all":
            src_x, src_y, src_w, src_h = vx, vy, vw, vh
            capture_source = "monitor:all"
        else:
            m_idx = int(monitor)
            target_m = next((m for m in monitors if m["index"] == m_idx), None)
            if not target_m:
                raise ValueError("Monitor %s not found; available monitors: 1..%d" % (monitor, len(monitors)))
            l, t, r, b = target_m["rect"]
            src_x, src_y, src_w, src_h = l, t, r - l, b - t
            capture_source = "monitor:%d" % m_idx
    else:
        src_x, src_y, src_w, src_h = 0, 0, phys_w, phys_h
        capture_source = "monitor:1"

    if src_w > max_width:
        dst_w = max_width
        dst_h = max(1, int(round(src_h * (max_width / float(src_w)))))
    else:
        dst_w, dst_h = src_w, src_h

    hdc_screen = None
    hdc_mem = None
    hbm = None
    old_obj = None
    src_bmp = ctypes.c_void_p()
    dst_bmp = ctypes.c_void_p()
    gfx = ctypes.c_void_p()
    tmp_path = None

    with GDIPLUS_LOCK:
        gdip = _ensure_gdiplus()
        try:
            hdc_screen = user32.GetDC(0)
            if not hdc_screen:
                raise RuntimeError("GetDC(0) failed")
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            if not hdc_mem:
                raise RuntimeError("CreateCompatibleDC failed")
            hbm = gdi32.CreateCompatibleBitmap(hdc_screen, src_w, src_h)
            if not hbm:
                raise RuntimeError("CreateCompatibleBitmap failed")
            old_obj = gdi32.SelectObject(hdc_mem, hbm)
            ok = gdi32.BitBlt(hdc_mem, 0, 0, src_w, src_h, hdc_screen, src_x, src_y, 0x40CC0020)
            if not ok:
                raise RuntimeError("BitBlt failed")

            st = gdip.GdipCreateBitmapFromHBITMAP(hbm, 0, ctypes.byref(src_bmp))
            if st != 0:
                raise RuntimeError("GdipCreateBitmapFromHBITMAP failed: %d" % st)

            save_bmp = src_bmp
            if dst_w != src_w or dst_h != src_h:
                st = gdip.GdipCreateBitmapFromScan0(dst_w, dst_h, 0, 0x00021808, None, ctypes.byref(dst_bmp))
                if st != 0:
                    raise RuntimeError("GdipCreateBitmapFromScan0 failed: %d" % st)
                st = gdip.GdipGetImageGraphicsContext(dst_bmp, ctypes.byref(gfx))
                if st != 0:
                    raise RuntimeError("GdipGetImageGraphicsContext failed: %d" % st)
                gdip.GdipSetInterpolationMode(gfx, 7)
                st = gdip.GdipDrawImageRectI(gfx, src_bmp, 0, 0, dst_w, dst_h)
                if st != 0:
                    raise RuntimeError("GdipDrawImageRectI failed: %d" % st)
                save_bmp = dst_bmp

            fd, tmp_path = tempfile.mkstemp(prefix="flaui_bridge_", suffix=".jpg")
            os.close(fd)

            q_val = ctypes.c_uint32(quality)
            enc_params = EncoderParameters()
            enc_params.Count = 1
            enc_params.Parameter[0].Guid = ENCODER_QUALITY_GUID
            enc_params.Parameter[0].NumberOfValues = 1
            enc_params.Parameter[0].Type = 4
            enc_params.Parameter[0].Value = ctypes.addressof(q_val)

            st = gdip.GdipSaveImageToFile(save_bmp, tmp_path, ctypes.byref(JPEG_CLSID), ctypes.byref(enc_params))
            if st != 0:
                raise RuntimeError("GdipSaveImageToFile failed: %d" % st)

            with open(tmp_path, "rb") as f:
                jpeg_bytes = f.read()
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            if gfx.value:
                gdip.GdipDeleteGraphics(gfx)
            if dst_bmp.value:
                gdip.GdipDisposeImage(dst_bmp)
            if src_bmp.value:
                gdip.GdipDisposeImage(src_bmp)
            if old_obj and hdc_mem:
                gdi32.SelectObject(hdc_mem, old_obj)
            if hbm:
                gdi32.DeleteObject(hbm)
            if hdc_mem:
                gdi32.DeleteDC(hdc_mem)
            if hdc_screen:
                user32.ReleaseDC(0, hdc_screen)

    meta = {
        "captureSource": capture_source,
        "monitors": [
            {"index": m["index"], "primary": m["primary"], "rect": m["rect"], "size": m["size"], "scale": m["scale"]}
            for m in monitors
        ],
        "virtualScreen": {"x": vx, "y": vy, "width": vw, "height": vh},
        "captureRegion": {"x": src_x, "y": src_y, "width": src_w, "height": src_h},
        "imageSize": {"width": dst_w, "height": dst_h},
        "scaleX": round(src_w / float(dst_w), 4),
        "scaleY": round(src_h / float(dst_h), 4),
        "quality": quality,
        "bytes": len(jpeg_bytes),
        "foregroundWindow": get_foreground_window_title(),
    }
    if matched_win:
        meta["window"] = {
            "title": matched_win["title"],
            "process": matched_win["process"],
            "monitor": matched_win["monitor"],
            "rect": matched_win["rect"],
        }
    with LAST_CAPTURE_META_LOCK:
        LAST_CAPTURE_META = meta
    return jpeg_bytes, meta


ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("union", INPUT_UNION)]


def resolve_click_coordinates(x, y, coord_space="physical", image_width=None, image_height=None):
    fx = float(x)
    fy = float(y)
    if coord_space == "image":
        with LAST_CAPTURE_META_LOCK:
            meta = dict(LAST_CAPTURE_META) if LAST_CAPTURE_META else None
        if meta is not None and not (image_width and image_height):
            reg = meta["captureRegion"]
            img = meta["imageSize"]
            px = int(round(reg["x"] + fx * (reg["width"] / float(img["width"]))))
            py = int(round(reg["y"] + fy * (reg["height"] / float(img["height"]))))
            return px, py
        if image_width and image_height:
            if meta is not None:
                reg = meta["captureRegion"]
                px = int(round(reg["x"] + fx * (reg["width"] / float(image_width))))
                py = int(round(reg["y"] + fy * (reg["height"] / float(image_height))))
                return px, py
            user32 = ctypes.windll.user32
            user32.GetSystemMetrics.argtypes = [ctypes.c_int]
            user32.GetSystemMetrics.restype = ctypes.c_int
            sw = user32.GetSystemMetrics(0)
            sh = user32.GetSystemMetrics(1)
            px = int(round(fx * sw / float(image_width)))
            py = int(round(fy * sh / float(image_height)))
            return px, py
        raise ValueError("coordSpace='image' requires a prior bridge_screenshot_compact call or explicit imageWidth/imageHeight")
    return int(round(fx)), int(round(fy))


def send_mouse_click(px, py, button="left", double_click=False):
    """HiDPI & mixed-DPI multi-monitor verified mouse click via SendInput + cursor pos verification."""
    user32 = ctypes.windll.user32
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = ctypes.c_uint
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL

    vx = user32.GetSystemMetrics(76)
    vy = user32.GetSystemMetrics(77)
    vw = user32.GetSystemMetrics(78) or user32.GetSystemMetrics(0)
    vh = user32.GetSystemMetrics(79) or user32.GetSystemMetrics(1)

    abs_x = max(0, min(65535, int(round((px - vx) * 65535.0 / max(1, vw - 1)))))
    abs_y = max(0, min(65535, int(round((py - vy) * 65535.0 / max(1, vh - 1)))))

    btn_map = {
        "left": (0x0002, 0x0004),
        "right": (0x0008, 0x0010),
        "middle": (0x0020, 0x0040),
    }
    if button not in btn_map:
        raise ValueError("Unsupported button: %r" % (button,))
    down_flag, up_flag = btn_map[button]

    def _emit(flags, dx=0, dy=0):
        inp = INPUT()
        inp.type = 0
        inp.union.mi = MOUSEINPUT(dx, dy, 0, flags, 0, 0)
        sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        if sent != 1:
            raise OSError("SendInput failed (returned %d)" % sent)

    # Move across virtual desktop, then verify cursor landed accurately across mixed-DPI monitors
    _emit(0x0001 | 0x8000 | 0x4000, abs_x, abs_y)
    time.sleep(0.02)
    cur = POINT()
    if user32.GetCursorPos(ctypes.byref(cur)):
        if abs(cur.x - px) > 2 or abs(cur.y - py) > 2:
            user32.SetCursorPos(px, py)
            time.sleep(0.02)

    time.sleep(0.02)
    _emit(down_flag)
    time.sleep(0.02)
    _emit(up_flag)
    if double_click:
        time.sleep(0.05)
        _emit(down_flag)
        time.sleep(0.02)
        _emit(up_flag)


# ---------------------------------------------------------------------------
# Accessibility Tree Pruning & Semantic Search
# ---------------------------------------------------------------------------

def filter_snapshot_tree(
    raw_text,
    query=None,
    roles=None,
    interactive_only=None,
    max_depth=None,
    max_results=60,
):
    lines = raw_text.splitlines()
    if not lines:
        return "[bridge_find_elements] empty snapshot"

    tokens = [t.lower() for t in re.split(r"\s+", (query or "").strip()) if t]
    role_set = {r.strip().lower() for r in (roles or []) if isinstance(r, str) and r.strip()}
    if interactive_only is None:
        interactive_only = (not tokens and not role_set)
    max_results = max(1, min(300, int(max_results or 60)))
    if max_depth is not None:
        max_depth = max(0, int(max_depth))

    stack = []
    total_nodes = 0
    matched = []
    non_node_prefix = []

    for line in lines:
        m = NODE_LINE_RE.match(line)
        if not m:
            if total_nodes == 0 and line.strip():
                non_node_prefix.append(line.strip())
            continue

        total_nodes += 1
        indent = len(m.group("indent"))
        depth = indent // 2
        role = m.group("role")
        role_l = role.lower()
        name = m.group("name") or ""
        rest = (m.group("rest") or "").strip()

        while stack and stack[-1][0] >= indent:
            stack.pop()

        label = ('%s "%s"' % (role, name[:40])) if name else role
        ancestors = [s[1] for s in stack if s[1]]
        stack.append((indent, label))

        if max_depth is not None and depth > max_depth:
            continue
        if role_set and role_l not in role_set:
            continue
        if interactive_only and role_l not in INTERACTIVE_ROLES:
            continue

        searchable = ("%s %s %s" % (role, name, rest)).lower()
        if tokens and not all(tok in searchable for tok in tokens):
            continue

        meaningful_anc = [a for a in ancestors if '"' in a][-2:]
        prefix = (" > ".join(meaningful_anc) + " > ") if meaningful_anc else ""
        ref_m = REF_RE.search(rest)
        ref_str = ref_m.group(1) if ref_m else ""
        node_desc = '%s "%s"' % (role, name) if name else role
        if rest:
            node_desc = "%s %s" % (node_desc, rest)
        matched.append((depth, ref_str, prefix + node_desc))

    if total_nodes == 0:
        return raw_text

    shown = matched[:max_results]
    reduction = round((1.0 - (len(shown) / float(max(1, total_nodes)))) * 100.0, 1)
    header_parts = [
        "total_nodes=%d" % total_nodes,
        "matched=%d" % len(matched),
        "shown=%d" % len(shown),
        "reduced=%.1f%%" % reduction,
    ]
    if tokens:
        header_parts.append("query=%r" % (query.strip(),))
    if role_set:
        header_parts.append("roles=%s" % sorted(role_set))
    if interactive_only:
        header_parts.append("interactiveOnly=true")
    if max_depth is not None:
        header_parts.append("maxDepth=%d" % max_depth)

    out = ["[bridge_find_elements] " + " | ".join(header_parts)]
    if non_node_prefix:
        out.extend(non_node_prefix[:3])

    if not shown:
        out.append(
            "No matching elements found. Next step: verify window is not minimized (use bridge_activate_window), "
            "retry with broader query / interactiveOnly=false, or call bridge_screenshot_compact."
        )
        return "\n".join(out)

    for depth, _ref, desc in shown:
        out.append("  [d%d] %s" % (depth, desc))

    if len(matched) > len(shown):
        out.append(
            "... (%d more matched elements omitted; narrow with query/roles/maxDepth or raise maxResults)"
            % (len(matched) - len(shown))
        )
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Virtual MCP Tool Definitions
# ---------------------------------------------------------------------------

VIRTUAL_TOOLS = [
    {
        "name": "bridge_windows",
        "description": (
            "MULTI-MONITOR aware window & display inspector (prefer over raw windows_list_windows). "
            "Lists all monitors (index, resolution, DPI, rect) and all open windows across ALL monitors "
            "with their monitor index (1/2/...), state (normal/minimized/maximized/hidden), process name, "
            "physical rect, and mapped FlaUI handle (w1, w2, ...)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional filter matching title or process name (supports aliases like wechat/weixin/微信)."},
                "includeHidden": {"type": "boolean", "description": "Also include hidden/tray-resident windows (default: false)."},
            },
        },
    },
    {
        "name": "bridge_activate_window",
        "description": (
            "ALWAYS call this BEFORE launching an app like WeChat/Chrome/VSCode! Finds an existing window "
            "across ALL monitors (including minimized windows and tray-hidden apps like Weixin.exe, avoiding "
            "multi-process Ambiguous errors), restores it IN-PLACE on its original monitor (e.g. stays on Monitor 2 "
            "without disturbing Monitor 1), focuses it, and returns its ready FlaUI handle + monitor + rect."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Window title keyword (e.g. '微信', 'Chrome', 'Muse'). Supports bilingual aliases."},
                "processName": {"type": "string", "description": "Process name without/with .exe (e.g. 'Weixin', 'WeChat', 'chrome')."},
                "moveToMonitor": {"type": "integer", "description": "Optional monitor index (1 or 2) ONLY if you explicitly want to move the window. Omit to keep IN-PLACE on its current monitor (recommended)."},
                "tryTray": {"type": "boolean", "description": "If window is hidden in system tray, automatically click its tray icon to wake it (default: true)."},
            },
        },
    },
    {
        "name": "bridge_find_elements",
        "description": (
            "FAST element locator (prefer over raw windows_snapshot for large windows). "
            "Captures the window's UIA tree locally inside the bridge and filters it by keyword, "
            "role, depth, or interactive-only controls, shrinking noise by 80-95%. Returned [ref=...] "
            "handles work directly with windows_click, windows_fill, and windows_batch."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "handle": {"type": "string", "description": "Window or popup handle (e.g. 'w1', 'm1'). Omit for foreground window."},
                "query": {"type": "string", "description": "Case-insensitive space-separated keywords matching element name/role/ref/AutomationId."},
                "roles": {"type": "array", "items": {"type": "string"}, "description": "Optional role whitelist (e.g. ['button', 'textbox', 'menuitem'])."},
                "interactiveOnly": {"type": "boolean", "description": "Keep only interactive controls. Defaults to true when query/roles are empty, false when query is set."},
                "maxDepth": {"type": "integer", "description": "Optional max tree indentation depth (e.g. 5)."},
                "maxResults": {"type": "integer", "description": "Max matched elements to return (default: 60, max: 300)."},
                "verbose": {"type": "boolean", "description": "Include AutomationId and BoundingRect from FlaUI (default: false)."},
            },
        },
    },
    {
        "name": "bridge_open",
        "description": (
            "Instantly open an application, UWP app (calc.exe, ms-settings:...), URL (https://...), "
            "file, or folder inside the interactive desktop session via ShellExecuteW. "
            "With reuseExisting=true (default), if the app is already running on ANY monitor (even minimized "
            "on Monitor 2 or in the tray), it restores & activates the existing window IN-PLACE instead of "
            "opening a duplicate instance on Monitor 1!"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "App name, executable path, UWP/protocol URI (e.g. 'Weixin.exe', 'calc.exe', 'ms-settings:bluetooth', 'https://example.com')."},
                "args": {"type": "string", "description": "Optional command line arguments."},
                "reuseExisting": {"type": "boolean", "description": "Reuse & restore an already-running window on any monitor before launching a new one (default: true)."},
                "waitMs": {"type": "integer", "description": "Milliseconds to wait for window creation before listing windows (default: 1000, max: 8000)."},
                "listWindows": {"type": "boolean", "description": "Automatically return refreshed window list after opening (default: true)."},
            },
            "required": ["target"],
        },
    },
    {
        "name": "bridge_paste",
        "description": (
            "IME-safe, 1-call text input for Chinese or long text. Writes text to Windows clipboard, "
            "optionally clicks ref to focus, optionally sends Ctrl+A, pastes with Ctrl+V, and optionally "
            "presses Enter."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to paste."},
                "ref": {"type": "string", "description": "Optional element ref to click before pasting."},
                "selectAll": {"type": "boolean", "description": "Send Ctrl+A before pasting to replace existing content (default: false)."},
                "submit": {"type": "boolean", "description": "Press Enter after pasting (default: false)."},
                "waitAfterMs": {"type": "integer", "description": "Wait duration after paste/submit in ms (default: 250, max: 5000)."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "bridge_screenshot_compact",
        "description": (
            "Multi-monitor & per-window visual fallback (~40-90 KB JPEG). "
            "Pass monitor=1, monitor=2, or monitor='all' for dual screens, OR pass title/processName "
            "to crop ONLY that window on whichever monitor it lives on (e.g. WeChat on Monitor 2). "
            "Returned coordinates work directly with bridge_click_xy (coordSpace='image') even across mixed DPI."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "monitor": {"description": "Monitor index (1, 2, ...) or 'all' for full virtual desktop. Default: 1 (ignored if title/processName/region is set)."},
                "title": {"type": "string", "description": "Optional window title keyword to capture ONLY that window on any monitor."},
                "processName": {"type": "string", "description": "Optional process name (e.g. 'Weixin', 'chrome') to capture ONLY that window on any monitor."},
                "maxWidth": {"type": "integer", "description": "Target max image width in px (default: 1280, range: 320..2560)."},
                "quality": {"type": "integer", "description": "JPEG quality 20..95 (default: 65)."},
                "region": {
                    "type": "object",
                    "description": "Optional physical pixel crop {x, y, width, height}.",
                    "properties": {
                        "x": {"type": "integer"},
                        "y": {"type": "integer"},
                        "width": {"type": "integer"},
                        "height": {"type": "integer"},
                    },
                },
            },
        },
    },
    {
        "name": "bridge_click_xy",
        "description": (
            "Mixed-DPI multi-monitor verified coordinate click fallback. "
            "Pass coordSpace='image' to pass (x, y) directly from the latest bridge_screenshot_compact "
            "(works accurately on Monitor 2 and per-window crops without manual offset math)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "X coordinate."},
                "y": {"type": "number", "description": "Y coordinate."},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "Mouse button (default: left)."},
                "doubleClick": {"type": "boolean", "description": "Double-click if true (default: false)."},
                "coordSpace": {"type": "string", "enum": ["image", "physical"], "description": "'image' maps from latest bridge_screenshot_compact; 'physical' uses raw screen pixels (default: physical)."},
                "imageWidth": {"type": "integer", "description": "Optional explicit image width when coordSpace='image'."},
                "imageHeight": {"type": "integer", "description": "Optional explicit image height when coordSpace='image'."},
                "waitAfterMs": {"type": "integer", "description": "Wait after click in ms before reading foreground title (default: 300, max: 5000)."},
            },
            "required": ["x", "y"],
        },
    },
]
VIRTUAL_TOOL_NAMES = {t["name"] for t in VIRTUAL_TOOLS}


def mcp_text_result(mid, text, is_error=False):
    return {
        "jsonrpc": "2.0",
        "id": mid,
        "result": {
            "content": [{"type": "text", "text": text}],
            "isError": bool(is_error),
        },
    }


def extract_first_text(rpc_resp):
    if not isinstance(rpc_resp, dict) or "error" in rpc_resp:
        return None
    content = rpc_resp.get("result", {}).get("content", [])
    parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Child Process Manager
# ---------------------------------------------------------------------------

class Child:
    """Owns the FlaUI.Mcp.exe stdio process and its pending replies."""

    def __init__(self):
        self.proc = None
        self.ready = False
        self.start_lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.pending = {}
        self.pending_lock = threading.Lock()

    def pid(self):
        p = self.proc
        return p.pid if (p is not None and p.poll() is None) else None

    def start(self):
        with self.start_lock:
            if self.proc is not None and self.proc.poll() is None and self.ready:
                return True
            self.stop()
            self.proc = subprocess.Popen(
                [EXE],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=HERE,
            )
            threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
            resp = self._raw_request({
                "jsonrpc": "2.0",
                "id": "__bridge_init__",
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "flaui-bridge", "version": BRIDGE_VERSION},
                },
            }, timeout=60)
            if resp is None or "error" in resp:
                log("initialize failed: %r" % (resp,))
                self.stop()
                return False
            self.notify({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.ready = True
            log("child up, initialize ok (pid %s)" % self.proc.pid)
            return True

    def stop(self):
        if self.proc is not None:
            try:
                self.proc.kill()
                self.proc.wait(timeout=3)
            except Exception:
                pass
            self.proc = None
        self.ready = False
        with self.pending_lock:
            for ev, holder in self.pending.values():
                holder["resp"] = None
                ev.set()
            self.pending.clear()

    def _reader(self, proc):
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    log("non-json stdout skipped: %.80s" % line)
                    continue
                mid = msg.get("id")
                if mid is not None and "method" in msg:
                    if msg["method"] == "ping":
                        self._send({"jsonrpc": "2.0", "id": mid, "result": {}}, proc=proc)
                    else:
                        self._send({
                            "jsonrpc": "2.0", "id": mid,
                            "error": {"code": -32601, "message": "bridge does not handle server requests"},
                        }, proc=proc)
                    continue
                if mid is not None:
                    with self.pending_lock:
                        slot = self.pending.pop(mid, None)
                    if slot is not None:
                        ev, holder = slot
                        holder["resp"] = msg
                        ev.set()
        except (ValueError, OSError) as exc:
            log("reader ended: %r" % (exc,))
        if self.proc is proc:
            self.ready = False

    def _send(self, msg, proc=None):
        data = json.dumps(msg, ensure_ascii=False) + "\n"
        with self.write_lock:
            target = proc or self.proc
            if target is None or target.stdin is None:
                raise OSError("child stdin unavailable")
            target.stdin.write(data)
            target.stdin.flush()

    def notify(self, msg):
        if self.proc is None or self.proc.poll() is not None:
            return False
        try:
            self._send(msg)
            return True
        except (OSError, ValueError) as exc:
            log("notify failed: %r" % (exc,))
            return False

    def _raw_request(self, msg, timeout=DEFAULT_RPC_TIMEOUT):
        mid = msg.get("id")
        ev = threading.Event()
        holder = {}
        with self.pending_lock:
            self.pending[mid] = (ev, holder)
        try:
            self._send(msg)
        except (OSError, ValueError) as exc:
            log("send failed: %r" % (exc,))
            with self.pending_lock:
                self.pending.pop(mid, None)
            return None
        if not ev.wait(timeout):
            with self.pending_lock:
                self.pending.pop(mid, None)
            return "__TIMEOUT__"
        return holder.get("resp")

    def request(self, msg, timeout=DEFAULT_RPC_TIMEOUT):
        if self.proc is None or self.proc.poll() is not None or not self.ready:
            if not self.start():
                return None
        resp = self._raw_request(msg, timeout=timeout)
        if resp == "__TIMEOUT__":
            log("timeout (%ds) waiting for id=%r method=%s -> resetting child" % (
                timeout, msg.get("id"), msg.get("method", "?"),
            ))
            with self.start_lock:
                self.stop()
            return None
        return resp


CHILD = Child()


# ---------------------------------------------------------------------------
# Activation Helper (shared by bridge_activate_window & bridge_open reuse)
# ---------------------------------------------------------------------------

def _get_flaui_windows():
    lw_resp = CHILD.request({
        "jsonrpc": "2.0",
        "id": next_internal_id(),
        "method": "tools/call",
        "params": {"name": "windows_list_windows", "arguments": {}},
    }, timeout=20)
    return parse_flaui_window_list(extract_first_text(lw_resp) or "")


def activate_existing_window(title=None, process_name=None, move_to_monitor=None, try_tray=True):
    """Find and restore an existing window across ALL monitors (in-place by default)."""
    monitors = enum_monitors()
    all_wins = enum_windows_rich(include_hidden=True, monitors=monitors)
    match = find_best_matching_window(all_wins, title=title, process_name=process_name)

    woke_via_tray = None
    terms = expand_aliases(title) | expand_aliases(process_name)

    # Case 1: No visible/minimized window found (either hidden in tray or completely hidden) -> try tray wake first
    if (match is None or not match["visible"]) and try_tray and terms:
        woke_via_tray = try_wake_from_tray(terms)
        if woke_via_tray:
            all_wins = enum_windows_rich(include_hidden=True, monitors=monitors)
            new_match = find_best_matching_window(all_wins, title=title, process_name=process_name)
            if new_match:
                match = new_match

    if match is None:
        return None

    prev_state = match["state"]
    prev_mon = match["monitor"]
    focus_hwnd_in_place(match["hwnd"], move_to_monitor=move_to_monitor, monitors=monitors)

    # Refresh state & FlaUI handle after restore/focus
    refreshed_wins = enum_windows_rich(include_hidden=False, monitors=monitors)
    after = next((w for w in refreshed_wins if w["hwnd"] == match["hwnd"]), None)
    if after is None:
        after = find_best_matching_window(refreshed_wins, title=title, process_name=process_name) or match

    flaui_wins = _get_flaui_windows()
    handle = match_flaui_handle(after, flaui_wins)

    # If FlaUI didn't list it yet (e.g. newly surfaced from tray), attach by exact PID
    if not handle and after.get("pid"):
        att_resp = CHILD.request({
            "jsonrpc": "2.0",
            "id": next_internal_id(),
            "method": "tools/call",
            "params": {"name": "windows_attach", "arguments": {"pid": after["pid"]}},
        }, timeout=15)
        att_txt = extract_first_text(att_resp) or ""
        hm = re.search(r'\b(w\d+)\b', att_txt)
        if hm:
            handle = hm.group(1)

    return {
        "handle": handle,
        "title": after["title"],
        "process": after["process"],
        "pid": after["pid"],
        "monitor": after["monitor"],
        "previousMonitor": prev_mon,
        "previousState": prev_state,
        "currentState": after["state"],
        "rect": after["rect"],
        "wokeViaTray": woke_via_tray,
        "inPlace": (move_to_monitor is None),
    }


def _looks_like_reusable_app(target):
    t = (target or "").strip()
    if not t:
        return None
    tl = t.lower()
    if "://" in tl or tl.startswith("ms-settings:") or tl.startswith("mailto:"):
        return None
    if os.path.isdir(t):
        return None
    if os.path.isfile(t) and not tl.endswith((".exe", ".lnk")):
        return None
    base = os.path.basename(t)
    stem = base[:-4] if base.lower().endswith((".exe", ".lnk")) else base
    # Don't reuse generic multi-instance editors/shells unless explicitly called via bridge_activate_window
    if stem.lower() in ("cmd", "powershell", "pwsh", "wt", "notepad", "explorer"):
        return None
    return stem


# ---------------------------------------------------------------------------
# Virtual Tool Dispatcher
# ---------------------------------------------------------------------------

def handle_virtual_tool(mid, name, args):
    args = args if isinstance(args, dict) else {}
    try:
        if name == "bridge_windows":
            monitors = enum_monitors()
            include_hidden = bool(args.get("includeHidden", False))
            query = (args.get("query") or "").strip()
            q_aliases = expand_aliases(query) if query else set()

            wins = enum_windows_rich(include_hidden=include_hidden, monitors=monitors)
            flaui_wins = _get_flaui_windows()

            lines = ["=== MONITORS (%d) ===" % len(monitors)]
            for m in monitors:
                tag = " [PRIMARY]" if m["primary"] else ""
                lines.append("  Monitor %d%s: %s @ rect=%s scale=%s" % (
                    m["index"], tag, m["size"], m["rect"], m["scale"],
                ))

            filtered = []
            for w in wins:
                if q_aliases:
                    wt = (w["title"] or "").lower()
                    wp = (w["process"] or "").lower()
                    if not any((a in wt or a in wp) for a in q_aliases if len(a) >= 2):
                        continue
                h = match_flaui_handle(w, flaui_wins)
                filtered.append((w, h))

            lines.append("=== WINDOWS (%d shown) ===" % len(filtered))
            for w, h in filtered:
                h_str = h if h else "-"
                lines.append(
                    '  [handle=%s | mon=%d | state=%s | proc=%s | pid=%d | rect=%s] "%s"' % (
                        h_str, w["monitor"], w["state"], w["process"], w["pid"], w["rect"], w["title"],
                    )
                )
            return mcp_text_result(mid, "\n".join(lines), is_error=False)

        if name == "bridge_activate_window":
            title = args.get("title")
            proc_name = args.get("processName")
            move_to = args.get("moveToMonitor")
            try_tray = bool(args.get("tryTray", True))
            if not title and not proc_name:
                return mcp_text_result(
                    mid,
                    "bridge_activate_window: provide 'title' and/or 'processName' (e.g. {'title':'微信'} or {'processName':'Weixin'})",
                    is_error=True,
                )
            res = activate_existing_window(
                title=title,
                process_name=proc_name,
                move_to_monitor=move_to,
                try_tray=try_tray,
            )
            if not res:
                return mcp_text_result(
                    mid,
                    "No existing window found for title=%r processName=%r across any monitor or tray. "
                    "You may now call bridge_open to launch it." % (title, proc_name),
                    is_error=True,
                )
            summary = json.dumps(res, ensure_ascii=False)
            tip = (
                "\nTip: Window is active IN-PLACE on Monitor %d. Use handle=%s with bridge_find_elements / windows_batch, "
                "or bridge_screenshot_compact(processName=%r) + bridge_click_xy(coordSpace='image') to operate directly on Monitor %d."
                % (res["monitor"], res["handle"] or "(check bridge_windows)", res["process"], res["monitor"])
            )
            return mcp_text_result(mid, summary + tip, is_error=False)

        if name == "bridge_find_elements":
            snap_args = {}
            if args.get("handle"):
                snap_args["handle"] = args["handle"]
            if args.get("verbose"):
                snap_args["verbose"] = True
            snap_resp = CHILD.request({
                "jsonrpc": "2.0",
                "id": next_internal_id(),
                "method": "tools/call",
                "params": {"name": "windows_snapshot", "arguments": snap_args},
            })
            if snap_resp is None:
                return mcp_text_result(mid, "bridge_find_elements: timeout calling windows_snapshot", is_error=True)
            if "error" in snap_resp:
                return {"jsonrpc": "2.0", "id": mid, "error": snap_resp["error"]}
            if snap_resp.get("result", {}).get("isError"):
                return {"jsonrpc": "2.0", "id": mid, "result": snap_resp["result"]}
            raw_text = extract_first_text(snap_resp) or ""
            filtered = filter_snapshot_tree(
                raw_text,
                query=args.get("query"),
                roles=args.get("roles"),
                interactive_only=args.get("interactiveOnly"),
                max_depth=args.get("maxDepth"),
                max_results=args.get("maxResults", 60),
            )
            return mcp_text_result(mid, filtered, is_error=False)

        if name == "bridge_open":
            target = (args.get("target") or "").strip()
            if not target:
                return mcp_text_result(mid, "bridge_open: 'target' is required", is_error=True)
            cmd_args = args.get("args")
            reuse_existing = bool(args.get("reuseExisting", True))
            wait_ms = max(0, min(8000, int(args.get("waitMs", 1000))))
            list_windows = bool(args.get("listWindows", True))

            if reuse_existing and not cmd_args:
                app_stem = _looks_like_reusable_app(target)
                if app_stem:
                    reused = activate_existing_window(process_name=app_stem, move_to_monitor=None, try_tray=True)
                    if reused:
                        msg = (
                            "Reused existing window IN-PLACE (did not launch duplicate):\n"
                            + json.dumps(reused, ensure_ascii=False)
                        )
                        return mcp_text_result(mid, msg, is_error=False)

            shell_open_target(target, cmd_args)
            if wait_ms > 0:
                time.sleep(wait_ms / 1000.0)
            fg = get_foreground_window_title()
            lines = [
                "Opened target: %s" % target,
                "Foreground window: %s" % (fg or "(none)"),
            ]
            if list_windows:
                lw_resp = CHILD.request({
                    "jsonrpc": "2.0",
                    "id": next_internal_id(),
                    "method": "tools/call",
                    "params": {"name": "windows_list_windows", "arguments": {}},
                }, timeout=20)
                lw_text = extract_first_text(lw_resp) if lw_resp else None
                if lw_text:
                    lines.append("--- windows_list_windows ---")
                    lines.append(lw_text)
            return mcp_text_result(mid, "\n".join(lines), is_error=False)

        if name == "bridge_paste":
            if "text" not in args or args["text"] is None:
                return mcp_text_result(mid, "bridge_paste: 'text' is required", is_error=True)
            text = str(args["text"])
            ref = args.get("ref")
            select_all = bool(args.get("selectAll", False))
            submit = bool(args.get("submit", False))
            wait_after = max(0, min(5000, int(args.get("waitAfterMs", 250))))

            clip_resp = CHILD.request({
                "jsonrpc": "2.0",
                "id": next_internal_id(),
                "method": "tools/call",
                "params": {"name": "windows_set_clipboard", "arguments": {"text": text}},
            }, timeout=20)
            if clip_resp is None or "error" in clip_resp or clip_resp.get("result", {}).get("isError"):
                return mcp_text_result(mid, "bridge_paste: failed to set clipboard", is_error=True)

            actions = []
            if ref:
                actions.append({"action": "click", "ref": ref})
                actions.append({"action": "wait", "ms": 80})
            if select_all:
                actions.append({"action": "keys", "keys": "Ctrl+A"})
                actions.append({"action": "wait", "ms": 40})
            actions.append({"action": "keys", "keys": "Ctrl+V"})
            if submit:
                actions.append({"action": "wait", "ms": 80})
                actions.append({"action": "keys", "keys": "Enter"})
            if wait_after > 0:
                actions.append({"action": "wait", "ms": wait_after})

            batch_resp = CHILD.request({
                "jsonrpc": "2.0",
                "id": next_internal_id(),
                "method": "tools/call",
                "params": {"name": "windows_batch", "arguments": {"actions": actions, "stopOnError": True}},
            }, timeout=30)
            if batch_resp is None:
                return mcp_text_result(mid, "bridge_paste: timeout running batch", is_error=True)
            if "error" in batch_resp:
                return {"jsonrpc": "2.0", "id": mid, "error": batch_resp["error"]}
            is_err = bool(batch_resp.get("result", {}).get("isError", False))
            btxt = extract_first_text(batch_resp) or ""
            summary = "Pasted %d chars%s%s.\n%s" % (
                len(text),
                (" into %s" % ref) if ref else "",
                " + Enter" if submit else "",
                btxt,
            )
            return mcp_text_result(mid, summary.strip(), is_error=is_err)

        if name == "bridge_screenshot_compact":
            jpeg_bytes, meta = capture_compact_jpeg(
                max_width=args.get("maxWidth", 1280),
                quality=args.get("quality", 65),
                region=args.get("region"),
                monitor=args.get("monitor"),
                title=args.get("title"),
                process_name=args.get("processName"),
            )
            b64 = base64.b64encode(jpeg_bytes).decode("ascii")
            meta_text = json.dumps(meta, ensure_ascii=False) + (
                "\nTip: pass (x, y) from this image directly to bridge_click_xy with coordSpace='image' "
                "(automatically maps across Monitor 1/2 & mixed DPI)."
            )
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "content": [
                        {"type": "text", "text": meta_text},
                        {"type": "image", "data": b64, "mimeType": "image/jpeg"},
                    ],
                    "isError": False,
                },
            }

        if name == "bridge_click_xy":
            if "x" not in args or "y" not in args:
                return mcp_text_result(mid, "bridge_click_xy: 'x' and 'y' are required", is_error=True)
            button = args.get("button", "left")
            double_click = bool(args.get("doubleClick", False))
            coord_space = args.get("coordSpace", "physical")
            wait_after = max(0, min(5000, int(args.get("waitAfterMs", 300))))
            px, py = resolve_click_coordinates(
                args["x"], args["y"],
                coord_space=coord_space,
                image_width=args.get("imageWidth"),
                image_height=args.get("imageHeight"),
            )
            send_mouse_click(px, py, button=button, double_click=double_click)
            if wait_after > 0:
                time.sleep(wait_after / 1000.0)
            fg = get_foreground_window_title()
            return mcp_text_result(
                mid,
                "Clicked physical (%d, %d) [button=%s, doubleClick=%s, coordSpace=%s]. Foreground window: %s" % (
                    px, py, button, double_click, coord_space, fg or "(none)",
                ),
                is_error=False,
            )

        return mcp_text_result(mid, "Unknown bridge tool: %s" % name, is_error=True)
    except Exception as exc:
        log("virtual tool err tool=%s err=%r" % (name, exc))
        return mcp_text_result(mid, "%s error: %s" % (name, exc), is_error=True)


# ---------------------------------------------------------------------------
# HTTP Server
# ---------------------------------------------------------------------------

class QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        exc_type, exc_val, _ = sys.exc_info()
        if exc_type in (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError):
            return
        log("http server error from %r: %r" % (client_address, exc_val))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _reply(self, code, body_bytes, ctype="application/json"):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body_bytes)))
            self.end_headers()
            if body_bytes:
                self.wfile.write(body_bytes)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            pass

    def do_GET(self):
        if self.path == "/health":
            body = json.dumps({
                "ok": True,
                "ready": CHILD.ready,
                "version": BRIDGE_VERSION,
                "pid": CHILD.pid(),
                "virtual_tools": [t["name"] for t in VIRTUAL_TOOLS],
            }).encode("utf-8")
            self._reply(200, body)
        else:
            self._reply(404, b"{}")

    def do_POST(self):
        if self.path != "/rpc":
            self._reply(404, b"{}")
            return
        key = load_key()
        given = self.headers.get("X-Bridge-Key", "")
        if not key or not hmac.compare_digest(given, key):
            self._reply(401, b'{"error":"unauthorized"}')
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._reply(400, b'{"error":"bad json"}')
            return

        method = msg.get("method", "?")
        if "id" not in msg:
            CHILD.notify(msg)
            self._reply(202, b"")
            return

        mid = msg.get("id")
        t0 = time.monotonic()
        tool_name = "-"
        resp = None

        if method == "tools/call":
            params = msg.get("params") or {}
            tool_name = params.get("name", "?")
            t_args = params.get("arguments") or {}

            if tool_name in VIRTUAL_TOOL_NAMES:
                resp = handle_virtual_tool(mid, tool_name, t_args)
            elif tool_name == "windows_snapshot" and isinstance(t_args, dict) and any(
                k in t_args for k in ("query", "roles", "maxDepth", "interactiveOnly", "maxResults")
            ):
                resp = handle_virtual_tool(mid, "bridge_find_elements", t_args)
            else:
                resp = CHILD.request(msg)
                if (
                    tool_name == "windows_launch"
                    and isinstance(resp, dict)
                    and resp.get("result", {}).get("isError")
                ):
                    content = resp["result"].get("content")
                    if isinstance(content, list) and content and isinstance(content[0], dict):
                        content[0]["text"] = (
                            content[0].get("text", "")
                            + "\n[bridge hint] For existing/minimized apps on Monitor 2 use bridge_activate_window; "
                              "for UWP/URLs/shortcuts use bridge_open."
                        )
        elif method == "tools/list":
            resp = CHILD.request(msg)
            if isinstance(resp, dict) and isinstance(resp.get("result", {}).get("tools"), list):
                existing = {t.get("name") for t in resp["result"]["tools"] if isinstance(t, dict)}
                for vt in VIRTUAL_TOOLS:
                    if vt["name"] not in existing:
                        resp["result"]["tools"].append(vt)
        else:
            resp = CHILD.request(msg)

        dur_ms = int((time.monotonic() - t0) * 1000)

        if resp is None:
            log("rpc timeout method=%s tool=%s dur_ms=%d" % (method, tool_name, dur_ms))
            body = json.dumps({
                "jsonrpc": "2.0", "id": mid,
                "error": {"code": -32000, "message": "bridge: no response from server (child reset)"},
            }).encode("utf-8")
            self._reply(504, body)
            return

        is_err = ("error" in resp) or bool(resp.get("result", {}).get("isError", False))
        status_tag = "err" if is_err else "ok"
        log("rpc %s method=%s tool=%s dur_ms=%d" % (status_tag, method, tool_name, dur_ms))
        self._reply(200, json.dumps(resp, ensure_ascii=False).encode("utf-8"))


def main():
    enable_dpi_awareness()
    if not os.path.exists(EXE):
        log("FlaUI.Mcp.exe missing next to bridge.py; exiting")
        return 1
    CHILD.start()
    server = QuietThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log("bridge v%s listening on 127.0.0.1:%d (ready=%s, virtual_tools=%d)" % (
        BRIDGE_VERSION, PORT, CHILD.ready, len(VIRTUAL_TOOLS),
    ))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        CHILD.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
