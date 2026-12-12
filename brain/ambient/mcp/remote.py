"""OAuth 2.1 authorization server for the remote (Streamable HTTP) MCP connector.

FastMCP mounts the OAuth endpoints (.well-known metadata, /register DCR, /authorize,
/token) and calls this provider. Because the server is exposed publicly via
Tailscale Funnel, the /authorize step is gated by a **passphrase consent page** —
the security boundary so only you can mint a token. Clients + tokens persist in
the (encrypted) meta table; auth codes are short-lived in-memory.
"""

from __future__ import annotations

import hashlib
import secrets
import time

from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizationParams,
    OAuthAuthorizationServerProvider, RefreshToken,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from ambient.store import db

SCOPE = "ambient"
CODE_TTL = 300
TOKEN_TTL = 30 * 24 * 3600
import json


def _mget(key: str):
    r = db.connect().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return json.loads(r["value"]) if r else None


def _mset(key: str, val) -> None:
    db.connect().execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(val)))


def _mdel(key: str) -> None:
    db.connect().execute("DELETE FROM meta WHERE key = ?", (key,))


def _hash(pw: str) -> str:
    return hashlib.sha256(("ambient:" + pw).encode()).hexdigest()


def ensure_passphrase() -> str | None:
    """Create the consent passphrase on first run; return the plaintext ONCE so
    it can be shown to the user, else None (already set)."""
    if _mget("oauth:passphrase"):
        return None
    pw = "-".join(secrets.token_hex(2) for _ in range(3))  # e.g. a1b2-c3d4-e5f6
    _mset("oauth:passphrase", _hash(pw))
    return pw


class AmbientOAuth(OAuthAuthorizationServerProvider):
    def __init__(self, issuer: str):
        self.issuer = issuer.rstrip("/")
        self._mem: dict = {}  # pending requests + auth codes (short-lived)

    # --- clients (DCR) ---
    async def get_client(self, client_id: str):
        d = _mget(f"oauth:client:{client_id}")
        return OAuthClientInformationFull(**d) if d else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        _mset(f"oauth:client:{client_info.client_id}", client_info.model_dump(mode="json"))

    # --- authorize -> passphrase consent page ---
    async def authorize(self, client, params: AuthorizationParams) -> str:
        rid = secrets.token_urlsafe(16)
        self._mem[f"req:{rid}"] = {"client_id": client.client_id,
                                   "params": params.model_dump(mode="json")}
        return f"{self.issuer}/consent?rid={rid}"

    def check_passphrase(self, pw: str) -> bool:
        h = _mget("oauth:passphrase")
        return bool(h) and secrets.compare_digest(h, _hash(pw))

    def issue_code(self, rid: str):
        """Called by the consent route after the passphrase checks out."""
        req = self._mem.pop(f"req:{rid}", None)
        if not req:
            return None
        p = req["params"]
        code = secrets.token_urlsafe(24)
        self._mem[f"code:{code}"] = {
            "code": code, "client_id": req["client_id"],
            "scopes": p.get("scopes") or [SCOPE],
            "code_challenge": p["code_challenge"],
            "redirect_uri": p["redirect_uri"],
            "redirect_uri_provided_explicitly": p["redirect_uri_provided_explicitly"],
            "resource": p.get("resource"),
            "expires_at": time.time() + CODE_TTL,
        }
        return self._mem[f"code:{code}"], p.get("state")

    async def load_authorization_code(self, client, authorization_code: str):
        d = self._mem.get(f"code:{authorization_code}")
        if not d or d["expires_at"] < time.time():
            return None
        return AuthorizationCode(**d)

    async def exchange_authorization_code(self, client, authorization_code) -> OAuthToken:
        self._mem.pop(f"code:{authorization_code.code}", None)
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        exp = int(time.time() + TOKEN_TTL)
        _mset(f"oauth:token:{access}", {"client_id": client.client_id,
              "scopes": authorization_code.scopes, "expires_at": exp,
              "resource": authorization_code.resource})
        _mset(f"oauth:refresh:{refresh}", {"client_id": client.client_id,
              "scopes": authorization_code.scopes, "expires_at": exp + TOKEN_TTL * 5})
        return OAuthToken(access_token=access, token_type="Bearer",
                          expires_in=TOKEN_TTL, scope=" ".join(authorization_code.scopes),
                          refresh_token=refresh)

    async def load_access_token(self, token: str):
        d = _mget(f"oauth:token:{token}")
        if not d or d["expires_at"] < time.time():
            return None
        return AccessToken(token=token, client_id=d["client_id"], scopes=d["scopes"],
                           expires_at=d["expires_at"], resource=d.get("resource"))

    async def load_refresh_token(self, client, refresh_token: str):
        d = _mget(f"oauth:refresh:{refresh_token}")
        if not d or d["expires_at"] < time.time():
            return None
        return RefreshToken(token=refresh_token, client_id=d["client_id"],
                            scopes=d["scopes"], expires_at=d["expires_at"])

    async def exchange_refresh_token(self, client, refresh_token, scopes) -> OAuthToken:
        access = secrets.token_urlsafe(32)
        sc = scopes or refresh_token.scopes
        _mset(f"oauth:token:{access}", {"client_id": client.client_id, "scopes": sc,
              "expires_at": int(time.time() + TOKEN_TTL), "resource": None})
        return OAuthToken(access_token=access, token_type="Bearer",
                          expires_in=TOKEN_TTL, scope=" ".join(sc),
                          refresh_token=refresh_token.token)

    async def revoke_token(self, token) -> None:
        t = getattr(token, "token", None)
        _mdel(f"oauth:token:{t}")
        _mdel(f"oauth:refresh:{t}")


def oauth_components(issuer: str):
    issuer = issuer.rstrip("/")
    settings = AuthSettings(
        issuer_url=issuer,
        resource_server_url=f"{issuer}/mcp",
        required_scopes=[SCOPE],
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
    )
    return settings, AmbientOAuth(issuer)


_FORM = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Authorize Ambient</title>
<body style="font:16px system-ui;background:#0d0f12;color:#e6e9ee;display:grid;
place-items:center;height:100vh;margin:0">
<form method=post style="background:#15191f;border:1px solid #232a33;border-radius:14px;
padding:28px;max-width:340px;text-align:center">
<div style="font-size:22px;margin-bottom:6px">◐ Authorize Ambient</div>
<div style="color:#8a93a0;font-size:13px;margin-bottom:16px">{msg}</div>
<input type=hidden name=rid value="{rid}">
<input name=passphrase type=password placeholder="consent passphrase" autofocus
 style="width:100%;padding:10px;border-radius:8px;border:1px solid #2b3a4f;
 background:#0d0f12;color:#e6e9ee;margin-bottom:12px">
<button style="width:100%;padding:10px;border:0;border-radius:8px;background:#3f7fd0;
 color:#fff;font-weight:600">Authorize</button></form></body>"""


def add_consent_route(mcp, provider: AmbientOAuth) -> None:
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, RedirectResponse

    @mcp.custom_route("/consent", methods=["GET", "POST"])
    async def consent(request: Request):  # noqa: ANN202
        if request.method == "GET":
            return HTMLResponse(_FORM.format(
                rid=request.query_params.get("rid", ""),
                msg="Enter your passphrase to let Claude read your Ambient context."))
        form = await request.form()
        if not provider.check_passphrase(form.get("passphrase", "")):
            return HTMLResponse(_FORM.format(rid=form.get("rid", ""),
                                msg="Incorrect — try again."), status_code=401)
        res = provider.issue_code(form.get("rid", ""))
        if not res:
            return HTMLResponse("Request expired — restart from Claude.", status_code=400)
        rec, state = res
        sep = "&" if "?" in rec["redirect_uri"] else "?"
        url = f"{rec['redirect_uri']}{sep}code={rec['code']}"
        if state:
            url += f"&state={state}"
        return RedirectResponse(url, status_code=302)
