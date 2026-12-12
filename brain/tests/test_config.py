import json

from ambient.config import DEFAULT_DENYLIST, Paths, Settings


def test_load_creates_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    p = Paths(tmp_path).ensure()
    s = Settings.load(p)
    assert s.paused is False
    assert s.redaction is True
    assert s.denylist_bundles == DEFAULT_DENYLIST
    # File materialised for the user to edit.
    assert p.config_path.exists()


def test_load_reads_existing(tmp_path):
    p = Paths(tmp_path).ensure()
    p.config_path.write_text(json.dumps({
        "paused": True, "denylist_bundles": ["com.example.secret"],
        "redaction": False, "text_retention_days": 7, "event_retention_days": 30,
    }))
    s = Settings.load(p)
    assert s.paused is True
    assert s.denylist_bundles == ["com.example.secret"]
    assert s.redaction is False
    assert s.text_retention_days == 7


def test_bad_file_falls_back_to_defaults(tmp_path):
    p = Paths(tmp_path).ensure()
    p.config_path.write_text("{ not valid json")
    s = Settings.load(p)
    assert s.redaction is True


def test_save_roundtrip(tmp_path):
    p = Paths(tmp_path).ensure()
    s = Settings(paused=True, denylist_bundles=["a"], redaction=False)
    s.save(p)
    again = Settings.load(p)
    assert again.paused is True
    assert again.denylist_bundles == ["a"]


def test_corrupt_config_is_preserved_not_clobbered(tmp_path, monkeypatch):
    # Regression: a momentarily-unreadable config must NOT be overwritten with defaults
    # (that silently wiped paused + radar settings). The file is preserved + recovers.
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    p = Paths(tmp_path).ensure()
    Settings(paused=True, relationship_radar=True).save(p)
    p.config_path.write_text("{ not valid json")            # simulate corruption / mid-write
    s = Settings.load(p)
    assert s.paused is False                                # in-memory defaults this once
    assert p.config_path.read_text().startswith("{ not valid")  # but the file is UNTOUCHED
    Settings(paused=True, relationship_radar=True).save(p)  # a good write recovers fully
    assert Settings.load(p).paused is True


def test_capture_mode_and_sensitive_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    s = Settings.load(Paths(tmp_path).ensure())
    assert s.capture_mode == "denylist"
    assert s.allowlist_bundles == []
    assert "bank" in s.sensitive_title_keywords
    # round-trips
    s.capture_mode = "allowlist"
    s.allowlist_bundles = ["com.apple.Safari"]
    s.save(Paths(tmp_path))
    again = Settings.load(Paths(tmp_path))
    assert again.capture_mode == "allowlist"
    assert again.allowlist_bundles == ["com.apple.Safari"]
