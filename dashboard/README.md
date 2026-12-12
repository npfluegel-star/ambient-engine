# Ambient Dashboard

A **dumb, private display** of the curated feed your device pushes — today's
meetings, recent catches, time-by-app, and active entities. It holds **zero
secrets and zero raw capture**: no window titles, OCR text, keystrokes, or
tokens ever reach it (the device strips everything to safe aggregates, and the
feed is asserted leak-free by `brain/tests/test_feed.py`).

## Endpoints
- `POST /ingest` — the device pushes the latest snapshot (bearer-token auth).
- `GET /` — renders the latest snapshot (mobile-friendly, auto-refreshes).
- `GET /healthz` — liveness.

## Deploy to Railway (Tailscale — recommended, never public)

1. Create a Railway service from this `dashboard/` directory (Dockerfile build).
2. Add a **Volume** mounted at `/data` (persists the snapshot + Tailscale state).
3. Set env vars:
   - `INGEST_TOKEN` — a long random string (the device's push credential).
   - `TS_AUTHKEY` — an **ephemeral, reusable** auth key from the Tailscale admin
     console (Settings → Keys). With this set, the app binds to localhost and is
     served **only on your tailnet** — it is never on the public internet.
   - `TS_HOSTNAME` — optional, defaults to `ambient-dashboard`.
4. Deploy. The dashboard is reachable at
   `https://ambient-dashboard.<your-tailnet>.ts.net` from any device on your
   tailnet (laptop, phone with the Tailscale app).
5. On the Mac: `cd ~/ambient && make connect-dashboard` (or
   `cd brain && uv run ambient sync --enable --url https://ambient-dashboard.<tailnet>.ts.net --token <INGEST_TOKEN>`).

## Alternative: Cloudflare Access (no Tailscale)

Leave `TS_AUTHKEY` unset (the app binds publicly), then put the Railway domain
behind **Cloudflare Access** with an email policy that admits only you. Point
`ambient sync --url` at the Cloudflare domain. The `/ingest` bearer token still
gates writes (exclude `/ingest` from the Access policy, or use a CF service
token for the device).

## Local dev
```sh
DATA_DIR=/tmp/ambient-dash INGEST_TOKEN=dev \
  uv run --with fastapi --with uvicorn --with jinja2 \
  uvicorn app.main:app --port 8099
```
