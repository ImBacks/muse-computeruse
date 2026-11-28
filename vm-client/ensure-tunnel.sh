#!/bin/bash
# On-demand tunnel check. Idempotent; safe to call any time.
# Forwards VM 127.0.0.1:18100 -> PC 127.0.0.1:8100 (FlaUI-MCP bridge).
#
# Exit codes:
#   0 = tunnel listening on 18100
#   2 = started it but no listener within 10s (PC likely off / Tailscale off / sshd down)
set -u
TUNNEL_SCRIPT="$(dirname "$0")/mcp-tunnel.sh"
PIDFILE="$HOME/workspace/mcp-client/mcp-tunnel.pid"
LOG="$HOME/workspace/mcp-client/tunnel-restarts.log"

if [ "${1:-}" = "--force" ]; then
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    TPID="$(cat "$PIDFILE")"
    PGID="$(ps -o pgid= -p "$TPID" 2>/dev/null | tr -d ' ')"
    if [ -n "$PGID" ]; then
      kill -TERM -- "-$PGID" 2>/dev/null || kill -TERM "$TPID" 2>/dev/null
    else
      kill -TERM "$TPID" 2>/dev/null
    fi
    echo "$(date -Is) tunnel force-restart: killed group of pid $TPID" >>"$LOG"
  fi
  for _ in $(seq 1 10); do
    ss -ltn 2>/dev/null | grep -q ':18100 ' || break
    sleep 0.5
  done
fi

if ss -ltn 2>/dev/null | grep -q ':18100 '; then
  exit 0
fi

if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  for _ in $(seq 1 10); do
    sleep 1
    if ss -ltn 2>/dev/null | grep -q ':18100 '; then
      exit 0
    fi
  done
  exit 2
fi

setsid "$TUNNEL_SCRIPT" >>"$LOG" 2>&1 </dev/null &
echo "$(date -Is) tunnel loop (re)started on demand" >>"$LOG"

for _ in $(seq 1 10); do
  sleep 1
  if ss -ltn 2>/dev/null | grep -q ':18100 '; then
    exit 0
  fi
done
exit 2
