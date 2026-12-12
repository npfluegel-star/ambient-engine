#!/bin/sh
# Run the dashboard. If TS_AUTHKEY is set, expose it ONLY on the Tailscale
# tailnet (bind localhost, never the public internet). Otherwise bind publicly
# (put Cloudflare Access in front, and rely on the /ingest bearer token).
set -e
PORT="${PORT:-8080}"
STATE="${DATA_DIR:-/data}/tailscale"

if [ -n "${TS_AUTHKEY:-}" ]; then
  echo "› starting tailscaled (userspace networking)…"
  mkdir -p "$STATE"
  tailscaled --tun=userspace-networking --statedir="$STATE" \
             --socks5-server=localhost:1055 &
  i=0
  until tailscale status >/dev/null 2>&1 || [ "$i" -ge 30 ]; do i=$((i+1)); sleep 0.5; done
  tailscale up --authkey="${TS_AUTHKEY}" --hostname="${TS_HOSTNAME:-ambient-dashboard}"
  # Serve the local app on the tailnet over HTTPS; nothing is exposed publicly.
  tailscale serve --bg --https=443 "http://127.0.0.1:${PORT}"
  exec uvicorn app.main:app --host 127.0.0.1 --port "${PORT}"
else
  exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT}"
fi
