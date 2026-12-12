# Pillar 1 — connector enforcement model (and the decisions that need you)

**Verified in code:** `feature/pillar1-connector-policy-v2` — `ambient/store/connector_allowlist.py`
(`is_connector_allowed` / `require_connector_allowed`), 181 tests, independently red-teamed (0.9). Positive neutral
allowlist + default-deny + exact-type fail-closed, frozenset code constant (can't be widened at runtime).

**The honest limit:** this code is a *decision layer*, and code alone cannot fully enforce the work-tenant wall,
because **MCP connectors are invoked by the claude.ai agent/session layer, not the Python brain** — there is no
in-process call site to gate. So the wall is two layers, and the binding one is yours to configure.

## The two-layer model

**Layer 1 — code policy (DONE, verified).** `is_connector_allowed(context, connector)`: in any non-default
(experiment/lens) `AMBIENT_CONTEXT`, only `{vercel, canva, terradev, context7, spotify, ambient}` are allowed;
every work-tenant connector, and anything unknown, is blocked fail-closed. The default (work-tenant) context is
unrestricted. This is the in-code record + a gate any launcher/wrapper can consult, and the audit assertion that a
context *should not* reach a connector.

**Layer 2 — session-launch mount (NEEDS YOU).** The real wall is: **an experiment session must be launched so it
only ever MOUNTS the neutral connectors.** A connector that isn't mounted can't be called regardless of code. This
is a claude.ai session/workspace configuration, and it's the load-bearing half.

## Why the neutral set still isn't "free" — the account-scoping residual

Even the 6 neutral connectors touch **your real accounts** today. The critic was explicit:
- **vercel / canva / terradev** are bound to *your* accounts → an experiment could list/touch work-tenant projects
  or brand assets. Real use needs a **separate, non-work-linked experiment identity/account.**
- **terradev** provisions real GPUs → needs a **spend cap.**
- **chrome** is deliberately *excluded* — a browser reaches authenticated work-tenant web apps (Affinity/Gmail/M365)
  regardless of connector blocking. Re-add only when bound to an **isolated Chrome profile with zero work-tenant
  logins** at launch.
- **obsidian / airtable** excluded — they hold work-adjacent data with no safe-scoped mode.

## Decisions that are yours (this is the "how sessions launch" input I flagged)

1. **How does an experiment session launch?** A separate claude.ai project/workspace with only the neutral connectors
   mounted? A launch script that sets `AMBIENT_CONTEXT` and the mount set? Something else?
2. **The separate experiment identity** — a Vercel/Canva/terradev account (or team) that is *not* linked to
   the work tenant, so a neutral mount can't reach work-tenant projects.
3. **The terradev spend cap** — the dollar/GPU ceiling for experiment provisioning.
4. **Chrome** — do you want browser automation in experiments at all? If so, on a dedicated clean profile only.

## What is safe to proceed with now (no decision needed)
Experiments confined to `{context7, spotify, ambient}` + *sim* actions (the Pillar-3 wall) touch nothing of yours and
need none of the above. The account-scoped connectors (vercel/canva/terradev) wait on decisions 1–3; chrome waits on 4.
