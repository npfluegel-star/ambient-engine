"""Pillar 1 (positive QD / MAP-Elites) — best VERIFIED solution per behavioural niche, so the system keeps diverse
stepping-stones instead of collapsing to one style. Only a verified solution may become an elite; a cell keeps its
fittest."""

import math

import pytest

from ambient.store import qd_archive as qd


def test_unverified_solution_is_rejected(store):
    r = qd.deposit(store, "cell:fast", "sol A", fitness=0.9, verified=False)
    assert r["admitted"] is False and qd.coverage(store) == 0     # only grounded solutions become elites


def test_nan_fitness_is_rejected_not_crashed(store):
    # REGRESSION (evaluator 0.85): NaN <= incumbent is always False, so a NaN fitness slipped the strictly-fitter
    # guard and crashed deposit() with a raw sqlite error. Reject malformed fitness cleanly up front.
    qd.deposit(store, "cell:fast", "good", fitness=0.9, verified=True)
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            qd.deposit(store, "cell:fast", "junk", fitness=bad, verified=True)
    assert qd.elite(store, "cell:fast")["solution"] == "good"     # incumbent untouched


def test_truthy_nonbool_verified_does_not_launder(store):
    # STRICT: verified must be exactly True — a truthy 1 / 'yes' must not become an elite (anti-laundering).
    for truthy in (1, "yes", [1]):
        assert qd.deposit(store, "c", "s", fitness=0.5, verified=truthy)["admitted"] is False
    assert qd.coverage(store) == 0


def test_verified_solution_fills_a_cell(store):
    r = qd.deposit(store, "cell:fast", "sol A", fitness=0.7, verified=True)
    assert r["admitted"] is True and qd.elite(store, "cell:fast")["solution"] == "sol A"


def test_only_strictly_fitter_replaces_the_elite(store):
    qd.deposit(store, "cell:fast", "sol A", fitness=0.7, verified=True)
    assert qd.deposit(store, "cell:fast", "sol B", fitness=0.7, verified=True)["admitted"] is False   # tie loses
    assert qd.deposit(store, "cell:fast", "sol C", fitness=0.6, verified=True)["admitted"] is False   # worse loses
    r = qd.deposit(store, "cell:fast", "sol D", fitness=0.9, verified=True)
    assert r["admitted"] is True and r["replaced"] is True
    assert qd.elite(store, "cell:fast")["solution"] == "sol D"


def test_diversity_preserved_across_cells(store):
    qd.deposit(store, "cell:fast", "quick sol", fitness=0.6, verified=True)
    qd.deposit(store, "cell:thorough", "careful sol", fitness=0.95, verified=True)
    qd.deposit(store, "cell:minimal", "tiny sol", fitness=0.5, verified=True)
    assert qd.coverage(store) == 3                                # three distinct niches, not one global winner
    assert qd.best(store)["cell"] == "cell:thorough"             # global best available...
    assert len(qd.elites(store)) == 3                            # ...but the whole diverse map is kept


def test_a_lower_cell_is_not_evicted_by_a_fitter_other_cell(store):
    qd.deposit(store, "cell:thorough", "careful", fitness=0.95, verified=True)
    qd.deposit(store, "cell:minimal", "tiny", fitness=0.5, verified=True)   # far worse, but a DIFFERENT niche
    assert qd.elite(store, "cell:minimal") is not None          # kept — diversity, not just the max
