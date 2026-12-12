"""Catch-precision fix: the entity triggers (entity_reentry/dropped_thread/cold_entity/decision_prompt) fired on
non-work entities — apps, MCP tools, system processes — that the user dismissed. is_work_entity gates them via
is_generic; this asserts the documented false-positive names are now excluded, and that real work entities are NOT
over-suppressed. Grounded in the user's verbatim dismissal reasons.
"""

import pytest

from ambient.store import entities


@pytest.mark.parametrize("name", [
    "Spotify", "loginwindow", "Box", "Airtable",          # the ones still leaking (this fix)
    "Claude", "Chrome", "Google", "example-user",            # already covered (regression guard)
    "Zoom", "WhatsApp", "windowserver",                   # obvious siblings
])
def test_documented_false_positive_entities_are_generic(name):
    assert entities.is_generic(name) is True              # case-insensitive; excluded from work triggers


@pytest.mark.parametrize("name", ["Acme Robotics", "Sequoia Capital", "mockingbird-v2", "Jane Founder"])
def test_real_work_entity_names_are_not_generic(name):
    assert entities.is_generic(name) is False              # no over-suppression of real deals/people/projects


def test_is_work_entity_excludes_a_generic_app(store):
    eid = entities.get_or_create(store, "Spotify")
    assert entities.is_work_entity(store, eid, "Spotify") is False    # an app is never a work entity


def test_is_work_entity_keeps_a_real_company(store):
    eid = entities.get_or_create(store, "Acme Robotics", kind="company")
    assert entities.is_work_entity(store, eid, "Acme Robotics") is True   # stored work kind still passes
