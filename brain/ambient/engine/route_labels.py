"""Find the label decisions worth the user's attention — and only those.

WHY: every routing label in this repo is Claude-authored, and Claude-authored labels have been wrong in
two distinct ways that cost real work.

  * CONTRADICTION. The same act — "commit and push everything" — was labeled `heavy` in six places and
    `plain` in four, across three files written in three different sessions. No classifier can satisfy
    both, and a whole tuning round was spent chasing a target that was internally inconsistent.
  * DRIFT. A label written to make a score look right is not a label. Two sets were burned that way
    before anyone noticed.

The user said he would keep labeling and spot-check rather than label a set himself, so the job here is to
make the spot-check cost minutes: surface only the cases where the label is genuinely in question, and
stay silent about the ~90% that are not.

Three signals, in descending order of how much they deserve a human:

  1. INCONSISTENT — two near-identical prompts, in any files, carrying different labels. At least one is
     wrong by construction, and this is the check that would have caught the git-transport mess before
     it burned two sets.
  2. DISPUTED — the classifier disagrees with the label. Usually the classifier is wrong; sometimes the
     label is, and those are the expensive ones because they teach the wrong thing forever.
  3. LONE — a prompt whose nearest neighbours all carry a different label. A singleton in its own
     neighbourhood is often a slip.

Read-only until `apply()` is called with an explicit verdict. Never edits a label on its own.
"""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable

ROUTES = ("none", "plain", "heavy")

#: Two prompts this similar are "the same ask" for labelling purposes. Tuned high on purpose — the goal
#: is a short list a human will actually read, not every loose resemblance.
NEAR_DUPLICATE = 0.72
#: Below this a pair is unrelated; between the two it is a neighbour for signal 3.
NEIGHBOUR = 0.55

_WS = re.compile(r"\s+")
_FILLER = re.compile(r"^\s*(ok(ay)?|so|now|well|wait|yes|yeah|yep|hey|alright|just|please)\b[\s,:-]*", re.I)


def _norm(text: str) -> str:
    """Compare on the ASK, not the throat-clearing. 'Ok so push it' and 'push it' are the same label
    question, and treating them as different is how a contradiction hides."""
    t = (text or "").strip().lower()
    for _ in range(4):
        t2 = _FILLER.sub("", t)
        if t2 == t:
            break
        t = t2
    return _WS.sub(" ", t).strip()


def load_sets(paths: Iterable[str | Path]) -> list[dict[str, Any]]:
    """Flatten every label file into one list, remembering which file each case came from."""
    out: list[dict[str, Any]] = []
    for p in paths:
        path = Path(p)
        try:
            d = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        for i, c in enumerate(d.get("cases") or []):
            if not c.get("prompt"):
                continue
            out.append({"file": path.name, "index": i, "prompt": c["prompt"],
                        "route": c.get("route"), "norm": _norm(c["prompt"])})
    return out


def _similar(a: str, b: str) -> float:
    # Cheap length prefilter — SequenceMatcher is O(n^2) and most pairs are nowhere close.
    la, lb = len(a), len(b)
    if not la or not lb or min(la, lb) / max(la, lb) < 0.5:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def inconsistent_pairs(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Near-identical prompts carrying DIFFERENT labels. At least one of each pair is wrong."""
    out = []
    for i in range(len(cases)):
        for j in range(i + 1, len(cases)):
            a, b = cases[i], cases[j]
            if a["route"] == b["route"]:
                continue
            r = _similar(a["norm"], b["norm"])
            if r >= NEAR_DUPLICATE:
                out.append({"kind": "inconsistent", "similarity": round(r, 3), "a": a, "b": b})
    return sorted(out, key=lambda x: -x["similarity"])


def lone_labels(cases: list[dict[str, Any]], min_neighbours: int = 2) -> list[dict[str, Any]]:
    """A case whose nearest neighbours ALL disagree with it. Often a slip, sometimes a real distinction —
    which is exactly why it wants a human rather than an automatic flip."""
    out = []
    for i, c in enumerate(cases):
        neigh = []
        for j, o in enumerate(cases):
            if i == j:
                continue
            r = _similar(c["norm"], o["norm"])
            if r >= NEIGHBOUR:
                neigh.append((r, o))
        if len(neigh) < min_neighbours:
            continue
        if all(o["route"] != c["route"] for _, o in neigh):
            neigh.sort(key=lambda x: -x[0])
            out.append({"kind": "lone", "case": c,
                        "neighbours": [{"route": o["route"], "prompt": o["prompt"][:90],
                                        "similarity": round(r, 3)} for r, o in neigh[:3]]})
    return out


def disputed(cases: list[dict[str, Any]], classify) -> list[dict[str, Any]]:
    """Where the classifier disagrees with the label. `classify` takes a prompt and returns a route."""
    out = []
    for c in cases:
        try:
            got = classify(c["prompt"])
        except Exception:      # noqa: BLE001 — a classifier failure is not a labelling question
            continue
        if got and got != c["route"]:
            out.append({"kind": "disputed", "case": c, "classifier": got})
    return out


def review(paths: Iterable[str | Path], classify=None, limit: int = 25) -> dict[str, Any]:
    """The short list. Inconsistencies first — they are provably wrong, the others are only suspicious."""
    cases = load_sets(paths)
    inc = inconsistent_pairs(cases)
    lone = lone_labels(cases)
    disp = disputed(cases, classify) if classify else []
    return {
        "total_cases": len(cases),
        "inconsistent": inc[:limit],
        "lone": lone[:limit],
        "disputed": disp[:limit],
        "counts": {"inconsistent": len(inc), "lone": len(lone), "disputed": len(disp)},
        # The number that matters to a human deciding whether to bother.
        "needs_attention": len({c["a"]["prompt"] for c in inc} | {c["b"]["prompt"] for c in inc}
                               | {c["case"]["prompt"] for c in lone}),
    }


def apply(path: str | Path, index: int, route: str, note: str | None = None) -> bool:
    """Set ONE label, by explicit instruction. Returns False rather than raising on a bad target.

    Deliberately one at a time and never inferred: a tool that can bulk-rewrite labels is a tool that
    can quietly move the benchmark, which is the failure this whole module exists to prevent.
    """
    if route not in ROUTES:
        return False
    p = Path(path)
    try:
        d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return False
    cases = d.get("cases") or []
    if not (0 <= index < len(cases)):
        return False
    before = cases[index].get("route")
    if before == route:
        return False
    cases[index]["route"] = route
    d.setdefault("_README", []).append(
        f"{route} <- {before} on case {index} by human review"
        + (f": {note}" if note else "")
        + ". Recorded so a label change is never silent.")
    p.write_text(json.dumps(d, indent=2) + "\n")
    return True
