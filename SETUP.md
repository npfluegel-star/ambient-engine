# Ambient — setup

One-time setup for the parts that need your accounts / machine. Nothing here
phones home; all credentials live in your macOS Keychain or local config.

---

## 0. macOS permissions (grant once to **AmbientAgent.app**)

The agent is a **code-signed `.app`** at `~/Applications/AmbientAgent.app` with a
stable signing identity, so a grant **persists across rebuilds** (no more
constant re-prompts). One-time:

```sh
make sign-setup        # create the local signing identity (once; "Always Allow" if asked)
make install-agents    # builds + signs + installs the .app
```

Then in **System Settings → Privacy & Security**:

1. If you previously granted a bare "AmbientAgent" (the old unsigned build),
   **remove those stale entries** under Screen Recording / Accessibility / Input
   Monitoring (they point at a hash that no longer exists).
2. Grant these to **AmbientAgent** (the `.app`) — once each, and they stick:

| Permission | Enables | Without it |
|---|---|---|
| **Accessibility** | window titles | titles are `null`, entity resolution falls back to app-only |
| **Input Monitoring** | keystroke capture | no `keystroke` events |
| **Screen Recording** | screen OCR | no `screen_ocr` events |
| **Calendars** | reads your Mac calendars (Google/iCloud/Exchange) into structured meeting data — no OAuth/admin | no calendar enrichments |

Passwords typed into secure fields are excluded by macOS and never captured.

> macOS 15 may still show a ~monthly Screen Recording reminder for non-notarized
> apps — that's Apple's privacy nudge, not a bug. Notarization (Apple Developer
> account) removes it; optional.

---

## 1b. Use Ambient in Claude Desktop / claude.ai (remote connector)

Claude Code (terminal) uses the **local** server (§1). The Desktop app + web can
only use **remote** connectors, so Ambient is also served — directly from your
Mac over **Tailscale Funnel** (your data never touches a third server) with OAuth.

One-time:
1. Install Tailscale + log in: `brew install tailscale` then `sudo tailscale up`.
2. Enable **HTTPS + Funnel** for this node: https://login.tailscale.com/admin/settings/funnel
3. `make remote-mcp` — serves the OAuth MCP server + funnels it, prints the URL +
   a one-time **consent passphrase**.
4. In Claude → **Settings → Connectors → Add custom connector** → paste the
   `https://<your-mac>.<tailnet>.ts.net/mcp` URL. When the authorize page opens,
   enter the consent passphrase.

Then *"Using ambient, what was I just working on?"* works in Desktop + web.

## 1. Register the MCP server with Claude Code (terminal — works now)

This is what lets a Claude session query your captured activity. The brain's
store already has whatever the agent has captured.

**Claude Code:**

```sh
claude mcp add ambient -- uv --directory ~/ambient/brain run ambient mcp
```

**Claude Desktop** — add to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "ambient": {
      "command": "uv",
      "args": ["--directory", "~/ambient/brain", "run", "ambient", "mcp"]
    }
  }
}
```

Then ask Claude things like *"what was I just doing?"* (`current_focus`),
*"summarize my last hour"* (`recall_recent_activity`), or *"search my history
for Acme"* (`search_history`). Tools: `current_focus`, `whats_open`,
`recall_recent_activity`, `context_for`, `search_history`, `get_catch`.

To actually be capturing, run the agent + brain (see README `make` targets) or
install the LaunchAgents (M7).

---

## 2. Install Ollama (for entity resolution + semantic search + summaries)

One command does install + start + pull + verify:

```sh
make ollama-setup
```

Or manually:

```sh
brew install ollama
ollama serve            # or launch the app
ollama pull nomic-embed-text
ollama pull llama3.1:8b
```

`ambient status` (or the menubar Status…) shows whether Ollama is up.

Without Ollama the system still runs: entity resolution falls back to rules
(known names + calendar attendees) and search uses keywords only. Ollama adds
semantic search and richer LLM-written context summaries.

---

## 3. Calendar OAuth apps (Outlook + Google Calendar, read-only)

You create two OAuth "apps" once; the pollers then read your calendars. Both use
the narrowest **read-only** scopes. After the cloud-console steps below, run
`make connect-calendars` to validate prerequisites and walk through both flows;
`ambient status` then shows connector readiness.

### Microsoft 365 (Outlook calendar) — Azure

1. https://entra.microsoft.com → **App registrations** → **New registration**.
2. Name `Ambient`. Supported accounts: *Accounts in this org directory only*
   (or your tenant). Redirect URI: **Public client/native** →
   `http://localhost:8400/callback`.
3. After creation, copy the **Application (client) ID** and **Directory (tenant) ID**.
4. **API permissions** → **Add** → Microsoft Graph → **Delegated** →
   `Calendars.Read` + `offline_access`. Grant consent.
5. (No client secret needed — native/public client + PKCE.)

Then: `cd brain && uv run ambient auth ms` (opens a browser; token → Keychain).

### Google Calendar — Google Cloud

1. https://console.cloud.google.com → create/select a project.
2. **APIs & Services** → enable **Google Calendar API**.
3. **OAuth consent screen** → External (or Internal if Workspace) → add yourself
   as a **test user**. Scope: `.../auth/calendar.readonly`.
4. **Credentials** → **Create credentials** → **OAuth client ID** →
   **Desktop app**. Download the client JSON.
5. Save it to `~/Library/Application Support/Ambient/google_client.json`.

Then: `cd brain && uv run ambient auth google` (browser loopback; token → Keychain).

> Provide the Azure client/tenant IDs via env or `ambient auth ms --client-id … --tenant …`.
> Nothing is committed to the repo.

---

## 4. Railway dashboard (optional — glance at your day from your phone)

A **private** display of a curated, non-sensitive feed (meetings, catch
summaries, time-by-app, entities). **No raw capture ever leaves the device** —
the brain strips everything to safe aggregates before pushing. Sync is **opt-in
and off by default**. Full guide: `dashboard/README.md`.

1. Deploy `dashboard/` to Railway (Dockerfile build) with a Volume at `/data`.
2. Set env: `INGEST_TOKEN` (random string) and `TS_AUTHKEY` (ephemeral Tailscale
   key) → the dashboard is served **only on your tailnet**, never public.
   (Or skip Tailscale and put it behind Cloudflare Access.)
3. On the Mac: `make connect-dashboard` (enter the URL + token). The brain then
   pushes every ~5 min while online. `ambient sync` shows status.
