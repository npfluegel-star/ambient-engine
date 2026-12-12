"""Convert Ambient's training corpus into MLX-LoRA format (prompt/completion),
split into train/valid/test. Two skills are taught:
  - activity labeling: on-screen context  ->  action label
  - catch relevance:   a proposed nudge   ->  useful / not useful
"""

from __future__ import annotations

import json
import os
import random
import sys

# Distill pairs are repeated this many times in the train set so a small generation
# corpus actually moves the LoRA against thousands of classification examples.
DISTILL_WEIGHT = 20

# Canonical twin task template — MUST match engine/prompts.py `_TWIN_TEMPLATE` so the
# twin is SERVED exactly the way it's TRAINED (else it's queried out-of-distribution).
TWIN_TEMPLATE = "{task}\n\nWrite it in the user's voice:"


def to_example(rec: dict) -> dict | None:
    if rec.get("kind") == "session":
        i = rec["input"]
        ctx = (i.get("context") or "")[:500]
        prompt = ("In a few words, name the user's activity from this on-screen "
                  f"context.\nApp: {i.get('app')}\nContext: {ctx}\nActivity:")
        completion = " " + (rec["label"]["action"] or "").strip()
    elif rec.get("kind") == "catch":
        i = rec["input"]
        prompt = ("Was this proactive nudge useful to the user? Answer 'useful' "
                  f"or 'not useful'.\nNudge ({i.get('trigger')}): {i.get('headline')}. "
                  f"{i.get('rationale') or ''}\nAnswer:")
        completion = " useful" if rec["label"].get("useful") else " not useful"
    elif rec.get("kind") == "distill":
        # Teacher pair: match the big model / Claude on the user's recurring task.
        i = rec["input"]
        prompt = TWIN_TEMPLATE.format(task=i.get("task"))
        completion = " " + (rec["label"].get("output") or "").strip()
    else:
        return None
    if not completion.strip():
        return None
    return {"prompt": prompt, "completion": completion}


def main() -> int:
    src = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser(
        "~/Library/Application Support/Ambient/training.jsonl")
    outdir = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
        os.path.dirname(__file__), "data")

    # Distill (generation) pairs are scarce and the most valuable, so they get special
    # handling: NEVER siphoned into valid/test, and UPWEIGHTED so a few dozen aren't
    # drowned by thousands of short classification examples.
    distill_ex, other_ex = [], []
    with open(src, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            ex = to_example(rec)
            if not ex:
                continue
            (distill_ex if rec.get("kind") == "distill" else other_ex).append(ex)

    random.seed(7)
    random.shuffle(other_ex)
    n = len(other_ex) + len(distill_ex)
    if n < 4:
        print(f"only {n} usable examples — need more captured data first", file=sys.stderr)
        return 1
    n_valid = max(1, int(len(other_ex) * 0.1))
    valid, test = other_ex[:n_valid], other_ex[n_valid:n_valid * 2]
    # All distill pairs go to train only, repeated DISTILL_WEIGHT× to move the LoRA.
    train = other_ex[n_valid * 2:] + distill_ex * DISTILL_WEIGHT
    random.shuffle(train)

    os.makedirs(outdir, exist_ok=True)
    for name, data in (("train", train), ("valid", valid), ("test", test or valid)):
        with open(os.path.join(outdir, f"{name}.jsonl"), "w", encoding="utf-8") as f:
            for e in data:
                f.write(json.dumps(e) + "\n")
    print(f"train={len(train)} valid={len(valid)} test={len(test or valid)} -> {outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
