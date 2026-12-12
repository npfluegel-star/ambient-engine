"""Pillar 1 (the Wall) — context isolation foundation.

An agent bound to a NAMED context (e.g. 'personal-exp') must get an isolated data-dir AND an isolated keychain
namespace, so it cannot NAME another context's data or credentials (the hard wall protecting the work tenant). The
DEFAULT context (no AMBIENT_CONTEXT) must be byte-identical to pre-context behavior. Model-free; no dirs created
(tests `_default_data_dir()`, not `paths()` which would `.ensure()`).
"""

import os

from ambient import config
from ambient.enrich import tokens


def _clear(monkeypatch):
    monkeypatch.delenv("AMBIENT_CONTEXT", raising=False)
    monkeypatch.delenv("AMBIENT_DATA_DIR", raising=False)


def test_default_context_is_byte_identical(monkeypatch):
    _clear(monkeypatch)
    d = config._default_data_dir()
    assert d.name == "Ambient" and "contexts" not in d.parts     # the existing path, untouched
    assert tokens._service() == "ambient"                        # the existing keychain service, untouched
    assert config.context() == ""


def test_named_context_isolates_datadir_and_keychain(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AMBIENT_CONTEXT", "personal-exp")
    d = config._default_data_dir()
    assert d.parts[-2:] == ("contexts", "personal-exp")          # isolated subtree → own sqlite/config/authority
    assert tokens._service() == "ambient.personal-exp"           # distinct keychain namespace
    assert config.context() == "personal-exp"


def test_named_context_cannot_collide_with_default(monkeypatch):
    """The wall: default and a named context share NO data-dir and NO keychain service."""
    _clear(monkeypatch)
    default_dir = config._default_data_dir()
    default_svc = tokens._service()
    monkeypatch.setenv("AMBIENT_CONTEXT", "personal-exp")
    assert config._default_data_dir() != default_dir             # different tree
    assert tokens._service() != default_svc                      # different keychain namespace
    # a personal-exp process asking keyring for the DEFAULT service is impossible — _service() is context-derived,
    # so it can only ever produce 'ambient.personal-exp', never 'ambient' (the work tenant's).
    assert tokens._service().startswith("ambient.") and tokens._service() != "ambient"


def test_context_is_sanitized_no_path_traversal(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AMBIENT_CONTEXT", "../../WorkTenant/evil!!")
    ctx = config.context()
    assert "/" not in ctx and ".." not in ctx and "!" not in ctx  # only alnum/-/_ survive
    d = config._default_data_dir()
    assert "contexts" in d.parts and ".." not in d.parts          # can't escape the contexts subtree


def test_explicit_data_dir_override_still_wins(monkeypatch, tmp_path):
    """AMBIENT_DATA_DIR (tests/ops escape hatch) overrides context — unchanged behavior."""
    _clear(monkeypatch)
    monkeypatch.setenv("AMBIENT_CONTEXT", "personal-exp")
    monkeypatch.setenv("AMBIENT_DATA_DIR", str(tmp_path))
    assert config._default_data_dir() == tmp_path                 # override wins, context ignored for the dir
