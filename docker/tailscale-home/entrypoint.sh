#!/bin/sh
# Hold a single interactive login URL, then hand off to containerboot so
# TS_SERVE_CONFIG (Funnel) is applied. containerboot itself retries
# login-interactive about every minute, which invalidates the previous URL.
set -eu
STATE="${TS_STATE_DIR:-/var/lib/tailscale}"
SOCK=/tmp/ts-login.sock
MARKER="$STATE/.logged-in"

if [ -f "$MARKER" ]; then
  exec /usr/local/bin/containerboot
fi

echo "tailscale-home: starting temporary daemon for a single interactive login"
tailscaled --socket="$SOCK" --statedir="$STATE" --tun=userspace-networking &
pid=$!
i=0
while [ ! -S "$SOCK" ]; do
  i=$((i + 1))
  if [ "$i" -gt 50 ]; then
    echo "tailscale-home: tailscaled socket did not appear" >&2
    exit 1
  fi
  sleep 0.2
done

echo "tailscale-home: waiting for login; the URL below stays valid until it is used"
tailscale --socket="$SOCK" up --hostname="${TS_HOSTNAME:-home}" --accept-dns=false
touch "$MARKER"
echo "tailscale-home: login complete; handing off to containerboot"
kill "$pid" 2>/dev/null || true
wait "$pid" 2>/dev/null || true
sleep 1
exec /usr/local/bin/containerboot
