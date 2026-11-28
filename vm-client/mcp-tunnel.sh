#!/bin/bash
# Self-healing SSH tunnel (no ControlMaster multiplexing).
# Forwards VM 127.0.0.1:18100 -> PC 127.0.0.1:8100 (FlaUI-MCP bridge).
#
# Required environment variables:
#   TAILSCALE_IP   your PC's Tailscale IP (the SSH target)
#   SSH_USER       the SSH account on the PC (key login, no password)
#   SSH_KEY        path to your SSH private key (0600)
# Optional:
#   EGRESS_PROXY   your VM's egress proxy host:port (host:port form).
#                  Set it only if your VM cannot reach the tailnet directly.
#   SSH_CMD (default /usr/bin/ssh), TUNNEL_LOG, TUNNEL_MAX_INITIAL_FAILURES=10,
#   TUNNEL_BACKOFF_BASE=5, TUNNEL_BACKOFF_MAX=60
set -u

# Die as a group when started via setsid. Run ssh & sleep in background + wait
# so SIGTERM/SIGINT interrupts immediately instead of being deferred by bash.
if [ "$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ')" = "$$" ]; then
  trap 'trap - EXIT TERM INT; kill 0 2>/dev/null; exit' EXIT TERM INT
fi

if [ -z "${TAILSCALE_IP:-}" ]; then
  echo "error: TAILSCALE_IP is not set — set it to your PC's Tailscale IP before use" >&2
  exit 2
fi
if [ -z "${SSH_USER:-}" ]; then
  echo "error: SSH_USER is not set — set it to the SSH account on the PC before use" >&2
  exit 2
fi
if [ -z "${SSH_KEY:-}" ]; then
  echo "error: SSH_KEY is not set — set it to the path of your SSH private key (0600)" >&2
  exit 2
fi

SSH_CMD="${SSH_CMD:-/usr/bin/ssh}"
LOG="${TUNNEL_LOG:-$HOME/workspace/mcp-client/tunnel-restarts.log}"
PIDFILE="$HOME/workspace/mcp-client/mcp-tunnel.pid"
MAX_INITIAL_FAILURES="${TUNNEL_MAX_INITIAL_FAILURES:-10}"
BACKOFF_BASE="${TUNNEL_BACKOFF_BASE:-5}"
BACKOFF_MAX="${TUNNEL_BACKOFF_MAX:-60}"
CONNECTED_SECS="${TUNNEL_CONNECTED_SECS:-30}"

echo $$ >"$PIDFILE"

failures=0
reconnects=0
connected_once=0
delay="$BACKOFF_BASE"

log() { echo "$(date -Is) $*" >>"$LOG"; }

SSH_OPTS=(
  -i "$SSH_KEY"
  -o StrictHostKeyChecking=accept-new
  -o "UserKnownHostsFile=$HOME/.ssh/known_hosts"
  -o BatchMode=yes
  -o ExitOnForwardFailure=yes
  -o ServerAliveInterval=30
  -o ServerAliveCountMax=3
  -L 18100:127.0.0.1:8100 -N
)
if [ -n "${EGRESS_PROXY:-}" ]; then
  SSH_OPTS+=(-o "ProxyCommand=nc -X connect -x $EGRESS_PROXY %h %p")
fi

while true; do
  start="$(date +%s)"
  "$SSH_CMD" "${SSH_OPTS[@]}" "$SSH_USER@$TAILSCALE_IP" &
  wait $!
  rc=$?
  elapsed=$(( $(date +%s) - start ))

  if [ "$elapsed" -ge "$CONNECTED_SECS" ]; then
    connected_once=1
    failures=0
    delay="$BACKOFF_BASE"
    log "tunnel dropped after ${elapsed}s (exit $rc); reconnecting"
  else
    if [ "$connected_once" -eq 1 ]; then
      reconnects=$((reconnects + 1))
      log "tunnel down after ${elapsed}s (exit $rc), reconnect attempt $reconnects (was connected before, retrying)"
    else
      failures=$((failures + 1))
      log "tunnel ssh exited after ${elapsed}s (exit $rc), consecutive fast failure $failures/$MAX_INITIAL_FAILURES"
      if [ "$failures" -ge "$MAX_INITIAL_FAILURES" ]; then
        log "giving up: PC never reachable after $failures attempts; next on-demand check will retry"
        exit 1
      fi
    fi
  fi

  sleep "$delay" &
  wait $!
  delay=$(( delay * 2 ))
  [ "$delay" -gt "$BACKOFF_MAX" ] && delay="$BACKOFF_MAX"
done
