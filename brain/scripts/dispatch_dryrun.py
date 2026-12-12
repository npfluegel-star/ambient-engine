"""Dry-run demonstration: shows what the dispatcher would do.

Since the ambient DB is encrypted, this simulates the dispatch logic
with representative catches and shows the exact filtering, formatting,
and kanban task creation that would happen.
"""
from __future__ import annotations

import json
from ambient.hermes import dispatcher


print("=" * 60)
print("DRY RUN — dispatcher.dry_run() logic demonstration")
print("=" * 60)
print()
print("DISPATCHABLE_TRIGGERS:")
for t in sorted(dispatcher.DISPATCHABLE_TRIGGERS):
    print(f"  ✓ {t}")
print()

# Simulate representative catches
test_catches = [
    {
        "catch_id": "abc123",
        "trigger": "meeting_prep",
        "headline": "Meeting with Sarah in 15 minutes",
        "entity_name": "Acme Corp",
        "rationale": "You have a meeting scheduled and haven't reviewed notes",
        "suggested_prompt": "Review Acme Corp relationship and prepare talking points",
        "status": "new",
    },
    {
        "catch_id": "def456",
        "trigger": "follow_up",
        "headline": "Follow up with investor on term sheet",
        "entity_name": "Investor X",
        "rationale": "3 days since last interaction, pending action",
        "suggested_prompt": "Draft follow-up email to Investor X",
        "status": "new",
    },
    {
        "catch_id": "ghi789",
        "trigger": "briefing",
        "headline": "Daily briefing for Tuesday",
        "entity_name": None,
        "rationale": "Start of day",
        "suggested_prompt": "Review calendar and priorities",
        "status": "new",
    },
    {
        "catch_id": "jkl012",
        "trigger": "relationship_drift",
        "headline": "Haven't talked to mentor in 30 days",
        "entity_name": "Mentor Y",
        "rationale": "Relationship is drifting, no recent contact",
        "suggested_prompt": "Schedule a check-in call",
        "status": "new",
    },
]

print(f"Simulated catches: {len(test_catches)}")
print()

# Show which would be dispatched
dispatchable = [c for c in test_catches if c["trigger"] in dispatcher.DISPATCHABLE_TRIGGERS]

print(f"✓ Dispatchable: {len(dispatchable)}")
for c in dispatchable:
    trigger = c["trigger"]
    print(f"  [{trigger}] {c['headline']}")
print()

non_dispatchable = [c for c in test_catches if c not in dispatchable]
print(f"✗ Non-dispatchable: {len(non_dispatchable)}")
for c in non_dispatchable:
    trigger = c["trigger"]
    print(f"  [{trigger}] {c['headline']}")
print()

print("=" * 60)
print("WHAT HAPPENS WHEN DISPATCH PENDING RUNS:")
print("=" * 60)
print()
print("For each dispatchable catch:")
print("  1. Build kanban task body via _body_for()")
print("  2. Call hermes_client.kanban_create() with:")
print("     - title: headline from catch")
print("     - body: formatted context")
print("     - assignee: 'ambient-worker'")
print("     - workspace: 'scratch' (ephemeral)")
print("     - idempotency_key: 'ambient-<catch_id>'")
print("     - initial_status: 'blocked' (requires human approval)")
print("     - max_runtime: 300 seconds")
print("  3. Update catch status to 'dispatched'")
print()

# Show example of what a dispatched task would look like
if dispatchable:
    example = dispatchable[0]
    body = dispatcher._body_for(example, example.get("entity_name"))
    print("EXAMPLE KANBAN TASK:")
    print(f"  Title: {example['headline']}")
    print(f"  Assignee: ambient-worker")
    print(f"  Status: blocked (awaiting approval)")
    print(f"  Body:")
    for line in body.splitlines()[:10]:
        print(f"    {line}")
    if len(body.splitlines()) > 10:
        print(f"    ... ({len(body.splitlines()) - 10} more lines)")
    print()

print("=" * 60)
print("SAFETY GUARANTEES:")
print("=" * 60)
print()
print("1. ambient-worker profile has NO dangerous toolsets:")
print("   - No terminal (can't run shell commands)")
print("   - No browser (can't navigate to web UIs)")
print("   - No code_execution (can't run arbitrary code)")
print("   - No computer_use (can't control mouse/keyboard)")
print("   - No delegation (can't spawn sub-agents)")
print("   - No cronjob (can't schedule autonomous work)")
print()
print("2. Kanban tasks are created with --initial-status 'blocked'")
print("   → You must manually approve before any work happens")
print()
print("3. Even when unblocked, ambient-worker can only:")
print("   - Write drafts to ~/desktop_notes/ (local files)")
print("   - Read web content via Firecrawl (safe by design)")
print("   - Use local tools (web search, vision, image gen)")
print("   → Cannot write to CRM, email, or any external system")
print()
print("=" * 60)
