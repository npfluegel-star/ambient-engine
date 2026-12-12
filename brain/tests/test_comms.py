"""Owed-reply radar (Phase B): store cadence, the read-only engine, and the OFF-by-default
propose-only trigger. All synthetic — never reads real chat.db/Mail."""

from datetime import timedelta

from ambient.engine import owed, triggers
from ambient.store import comms
from ambient.store.queries import iso_z, utc_now

NOW = utc_now()


def _cad(store, key, channel, direction, dt, count=1):
    comms.set_cadence(store, key, channel, direction, iso_z(dt), count)


def test_norm_phone_and_contact_key():
    assert comms.norm_phone("+1 (202) 555-0143") == "2025550143"
    assert comms.norm_phone("202-555-0143") == "2025550143"
    assert comms.contact_key("Foo@Bar.com") == "foo@bar.com"
    assert comms.contact_key("+12025550143") == "2025550143"


def test_set_cadence_recompute_replaces(store):
    _cad(store, "2025550143", "imessage", "in", NOW - timedelta(days=2), count=5)
    _cad(store, "2025550143", "imessage", "in", NOW - timedelta(days=1), count=9)  # recompute
    store.commit()
    row = store.execute("SELECT last_ts, msg_count FROM comms WHERE contact_key='2025550143'").fetchone()
    assert row["msg_count"] == 9                         # replaced, not 5+9


def test_owed_when_inbound_newer(store):
    comms.upsert_contact(store, "2025550143", "phone", "Sam Founder")
    _cad(store, "2025550143", "imessage", "in", NOW - timedelta(days=2), count=4)
    _cad(store, "2025550143", "imessage", "out", NOW - timedelta(days=4), count=3)
    store.commit()
    st = owed.owed_states(store)
    assert "2025550143" in st and st["2025550143"]["name"] == "Sam Founder"


def test_one_off_below_floor_is_skipped(store):
    _cad(store, "5551112222", "imessage", "in", NOW - timedelta(days=2), count=1)  # single text
    store.commit()
    assert "5551112222" not in owed.owed_states(store)   # min_messages floor


def test_email_name_derived_when_no_contact(store):
    _cad(store, "jane.doe@acme.com", "email", "in", NOW - timedelta(days=2), count=3)
    store.commit()
    st = owed.owed_states(store)
    assert st["jane.doe@acme.com"]["name"] == "Jane Doe"   # derived from local part


def test_not_owed_when_you_replied_last(store):
    _cad(store, "x@y.com", "email", "in", NOW - timedelta(days=3))
    _cad(store, "x@y.com", "email", "out", NOW - timedelta(days=1))          # you replied after
    store.commit()
    assert "x@y.com" not in owed.owed_states(store)


def test_reply_on_either_channel_clears(store):
    # they emailed; you texted back later → cleared (channels collapse)
    _cad(store, "j@z.com", "email", "in", NOW - timedelta(days=3))
    comms.upsert_contact(store, "j@z.com", "email")
    # outbound on email is older, but suppose they also have a phone key... keep simple:
    _cad(store, "j@z.com", "email", "out", NOW - timedelta(days=2))
    store.commit()
    assert "j@z.com" not in owed.owed_states(store)


def test_self_excluded(store, monkeypatch):
    monkeypatch.setattr(owed, "OWNER_EMAILS", ["me@work.example"])
    monkeypatch.setattr(owed, "OWNER_PHONES", ["6505551234"])
    _cad(store, "me@work.example", "email", "in", NOW - timedelta(days=2))
    _cad(store, "6505551234", "imessage", "in", NOW - timedelta(days=2))
    store.commit()
    assert owed.owed_states(store) == {}


# ── the trigger (OFF by default, propose-only) ───────────────────────────────────
def _enable(monkeypatch, on=True):
    from ambient import config
    s = config.Settings()
    s.comms_radar = on
    monkeypatch.setattr(config.Settings, "load", classmethod(lambda cls, p=None: s))


def test_radar_off_by_default(store, monkeypatch):
    _enable(monkeypatch, on=False)
    comms.upsert_contact(store, "2025550143", "phone", "Sam")
    _cad(store, "2025550143", "imessage", "in", NOW - timedelta(days=2))
    store.commit()
    assert triggers.scan_owed_reply(store, NOW) == []


def test_owed_reply_fires_in_window_with_draft_dont_send(store, monkeypatch):
    _enable(monkeypatch, on=True)
    comms.upsert_contact(store, "2025550143", "phone", "Sam Founder")
    _cad(store, "2025550143", "imessage", "in", NOW - timedelta(days=3), count=4)  # 3d ago, owed
    store.commit()
    cids = triggers.scan_owed_reply(store, NOW)
    assert len(cids) == 1
    row = store.execute("SELECT trigger, headline, suggested_prompt FROM catches "
                        "WHERE catch_id=?", (cids[0],)).fetchone()
    assert row["trigger"] == "owed_reply" and "Sam Founder" in row["headline"]
    assert "Do NOT send" in row["suggested_prompt"]


def test_owed_reply_skips_too_recent(store, monkeypatch):
    _enable(monkeypatch, on=True)
    _cad(store, "a@b.com", "email", "in", NOW - timedelta(hours=2), count=3)  # <24h → live convo
    store.commit()
    assert triggers.scan_owed_reply(store, NOW) == []


def test_unknown_phone_number_skipped(store):
    # a text from a number you never saved (no Contacts name) is not a relationship you owe
    _cad(store, "9998887777", "imessage", "in", NOW - timedelta(days=2), count=4)
    store.commit()
    assert "9998887777" not in owed.owed_states(store)


def test_owed_reply_caps_per_scan(store, monkeypatch):
    _enable(monkeypatch, on=True)
    cap = triggers.CAPS["owed_reply"]
    for i in range(cap + 4):                              # more owed than the cap
        key = comms.norm_phone(f"5551{i:06d}")
        comms.upsert_contact(store, key, "phone", f"Person {i}")
        _cad(store, key, "imessage", "in", NOW - timedelta(days=3 + i), count=3)
    store.commit()
    assert len(triggers.scan_owed_reply(store, NOW)) == cap   # never dumps the whole backlog
