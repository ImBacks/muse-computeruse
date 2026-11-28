#!/usr/bin/env python3
"""Minimal client for the FlaUI-MCP bridge on the target PC.

Talks JSON-RPC over HTTP to http://127.0.0.1:18100/rpc (SSH tunnel to the
bridge in the PC's interactive session). The bridge owns the MCP initialize
handshake, so this client sends tools/list and tools/call directly.

Usage:
  flaui_call.py list-tools
  flaui_call.py call <tool> '<json-args>'
  flaui_call.py health
"""
import base64
import itertools
import json
import os
import random
import subprocess
import sys
import time

import httpx

URL = "http://127.0.0.1:18100"
HERE = os.path.dirname(os.path.abspath(__file__))
KEY_FILE = os.path.join(HERE, "flaui_bridge_key")
_ids = itertools.count(random.randint(100_000, 900_000) * 1000)


def _key():
    with open(KEY_FILE, "r", encoding="utf-8") as f:
        return f.read().strip()


_healed = False


def _heal_tunnel(force=False):
    global _healed
    if _healed:
        return 2
    _healed = True
    print("[flaui_call] connection failed; running ensure-tunnel.sh%s once"
          % (" --force" if force else ""), file=sys.stderr)
    try:
        p = subprocess.run(
            ["bash", "-c",
             "set -a; [ -f ./tunnel.env ] && . ./tunnel.env; "
             "./ensure-tunnel.sh" + (" --force" if force else "")],
            cwd=HERE, capture_output=True, text=True, timeout=90)
        return p.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        print("[flaui_call] ensure-tunnel failed: %r" % (exc,),
              file=sys.stderr)
        return 2


_HEALABLE = (httpx.ConnectError, httpx.ConnectTimeout,
             httpx.RemoteProtocolError, httpx.ReadError)


def _heal_for(exc):
    return _heal_tunnel(
        force=not isinstance(exc, (httpx.ConnectError,
                                   httpx.ConnectTimeout)))


def rpc(method, params=None, timeout=120):
    payload = {"jsonrpc": "2.0", "id": next(_ids), "method": method}
    if params is not None:
        payload["params"] = params
    try:
        with httpx.Client(trust_env=False, timeout=timeout) as c:
            r = c.post(URL + "/rpc", json=payload,
                       headers={"X-Bridge-Key": _key()})
    except _HEALABLE as exc:
        if _heal_for(exc) != 0:
            raise RuntimeError(
                "bridge unreachable and ensure-tunnel could not restore "
                "it (PC off / not logged in / Tailscale or sshd down) — "
                "do not retry in a loop")
        payload["id"] = next(_ids)
        with httpx.Client(trust_env=False, timeout=timeout) as c:
            r = c.post(URL + "/rpc", json=payload,
                       headers={"X-Bridge-Key": _key()})
    r.raise_for_status()
    return r.json()


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "health":
        try:
            with httpx.Client(trust_env=False, timeout=15) as c:
                r = c.get(URL + "/health")
        except _HEALABLE as exc:
            if _heal_for(exc) != 0:
                print('{"ok": false, "error": "tunnel down, heal failed"}')
                return 1
            with httpx.Client(trust_env=False, timeout=15) as c:
                r = c.get(URL + "/health")
        print(r.text)
        return 0
    if cmd == "list-tools":
        resp = rpc("tools/list")
        tools = resp.get("result", {}).get("tools", [])
        for t in tools:
            print(t["name"])
        print("TOTAL", len(tools))
        return 0
    if cmd == "call":
        name = argv[2]
        args = json.loads(argv[3]) if len(argv) > 3 else {}
        resp = rpc("tools/call", {"name": name, "arguments": args})
        content = resp.get("result", {}).get("content", [])
        stamp = time.strftime("%Y%m%d_%H%M%S")
        for i, item in enumerate(content):
            if item.get("type") == "image" and item.get("data"):
                raw = base64.b64decode(item["data"])
                mime = item.get("mimeType", "image/jpeg")
                ext = "png" if "png" in mime.lower() else "jpg"
                path = "/tmp/flaui_shot_%s_%d.%s" % (stamp, i, ext)
                with open(path, "wb") as f:
                    f.write(raw)
                resp["result"]["content"][i] = {
                    "type": "image",
                    "mimeType": mime,
                    "bytes": len(raw),
                    "saved_to": path,
                }
        print(json.dumps(resp, ensure_ascii=False, indent=1))
        return 0
    print("unknown command:", cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
