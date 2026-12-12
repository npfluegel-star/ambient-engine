"""Map a session's action label (+ app) to a small set of work categories — the
shared layer behind the daily scorecard and the proactive briefs.

Rule-first and deterministic: the `action` labels are already LLM-derived, so a
keyword map over them is cheap and good enough. First matching rule wins, so order
specific → generic.
"""

from __future__ import annotations

CATEGORIES = ["dealflow", "building", "comms", "meetings",
              "research", "admin", "personal"]

# Work vs not. Moving between WORK categories is work staying work — a day spent
# building → dealflow → research is one continuous stretch of work, not three
# interruptions. Only leaving WORK entirely breaks the stretch.
WORK = frozenset({"dealflow", "building", "comms", "research", "admin"})
NON_WORK = frozenset({"personal"})
# 'meetings' is neither: it's work, but interactive rather than heads-down, so it
# bounds a deep-work stretch without counting as thrash.


def is_work(category: str | None) -> bool:
    return category in WORK

# Ordered (action-keyword) rules — first match wins. Personal sits BEFORE research
# so "reading sports news" doesn't get filed under research.
_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("meetings", ("meeting", "call with", "zoom", "granola", "1:1", "standup",
                  "sync with", "huddle", "interview")),
    ("dealflow", ("deal", "diligence", "affinity", "harmonic", "linkedin",
                  "investor", "invest", "founder", "portfolio", "pitch", "memo",
                  "cap table", "term sheet", "fundrais", "startup", "dealflow",
                  "pipeline", "airtable")),
    ("building", ("code", "pull request", " pr ", "terminal", "commit", "git",
                  "deploy", "debug", "build", "server", "config", "job flow",
                  "agent", "test", "function", "api", "database", "schema",
                  "migration", "script", "extraction", "compil", "repo", "pdf",
                  "ambient", "tailscale", "mcp")),
    ("comms", ("email", "inbox", "outlook", "gmail", "message", "slack",
               "reply", "respond", "texting", "imessage", "superhuman")),
    ("personal", ("sports", "world cup", "news", "youtube", "music", "espn",
                  "athletic", "match result", "game", "twitter", "personal",
                  "shopping", "weather", "breakfast", "lunch", "dinner", "recipe",
                  "happy hour", "rsvp")),
    ("research", ("article", "notion", "documentation", "research", "reading",
                  "wikipedia", "report", "whitepaper", "primer", "spreadsheet")),
    ("admin", ("settings", "security", "entra", "account", "install", "airdrop",
               "permission", "preferences", "system", "calendar", "reminder",
               "password", "billing")),
]

_FALLBACK_APP = {
    "Terminal": "building", "iTerm2": "building", "Warp": "building",
    "Microsoft Outlook": "comms", "Messages": "comms", "Mail": "comms",
    "Slack": "comms", "Superhuman": "comms",
    "Notion": "research", "Preview": "research",
    "System Settings": "admin", "Calendar": "admin", "Reminders": "admin",
}


def categorize(action: str | None, app_name: str | None = None) -> str:
    """Best work category for a session. Defaults to 'research' (reading/browsing)
    when nothing matches and the app is unknown."""
    a = (action or "").lower()
    for cat, kws in _RULES:
        if any(k in a for k in kws):
            return cat
    if app_name and app_name in _FALLBACK_APP:
        return _FALLBACK_APP[app_name]
    return "research"
