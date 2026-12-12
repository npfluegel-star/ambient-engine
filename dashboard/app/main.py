"""Ambient dashboard — a private display of the device-pushed feed.

A dumb display: the device pushes a curated, non-sensitive snapshot to /ingest;
GET / renders the latest. No raw capture ever reaches here. Access is gated at
the network layer (Tailscale / Cloudflare Access); /ingest also checks a bearer
token so only the device can write.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
SNAPSHOT = DATA_DIR / "snapshot.json"
INGEST_TOKEN = os.environ.get("INGEST_TOKEN", "")

app = FastAPI(title="Ambient Dashboard", docs_url=None, redoc_url=None)
templates = Jinja2Templates(
    directory=str(Path(__file__).parent / "templates"))


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "has_snapshot": SNAPSHOT.exists()}


@app.post("/ingest")
async def ingest(request: Request, authorization: str = Header(default="")) -> JSONResponse:
    if not INGEST_TOKEN or authorization != f"Bearer {INGEST_TOKEN}":
        raise HTTPException(status_code=401, detail="unauthorized")
    body = await request.body()
    try:
        feed = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="bad json")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SNAPSHOT.with_suffix(".tmp")
    tmp.write_text(json.dumps(feed))
    tmp.replace(SNAPSHOT)
    return JSONResponse({"ok": True})


def _load_snapshot() -> dict | None:
    try:
        return json.loads(SNAPSHOT.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    feed = _load_snapshot()
    max_mins = max((a.get("active_minutes", 0) for a in (feed or {}).get("time_by_app", [])),
                   default=1) or 1
    return templates.TemplateResponse(
        request, "index.html", {"feed": feed, "max_mins": max_mins})
