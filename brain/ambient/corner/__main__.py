"""The Corner — CLI: the kill switch + the honest mirror.

    python -m ambient.corner off            # shut up entirely (I'm shipping)
    python -m ambient.corner on             # resume
    python -m ambient.corner mute <tech>    # silence one technique
    python -m ambient.corner unmute <tech>
    python -m ambient.corner status         # mute state + per-technique mirror
    python -m ambient.corner mirror         # just the mirror
"""

from __future__ import annotations

import sys

from .playbook import PLAYBOOK
from .state import CornerState, load_mute, save_mute


def _mirror() -> str:
    st = CornerState()
    rows = {r["name"]: r for r in st.mirror()}
    st.close()
    lines = []
    for name, t in sorted(PLAYBOOK.items(), key=lambda kv: -kv[1].rung):
        r = rows.get(name)
        state = r["state"] if r else "unseen"
        detail = ""
        if r and state == "reaching":
            detail = f" ({r['reaches']} reaches, streak {r['good_streak']}/3)"
        elif r and state == "internalized":
            detail = " ✓"
        lines.append(f"  · {name} · rung {t.rung}: {state}{detail}")
    return "🥊 The Corner — mirror\n" + "\n".join(lines)


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    cmd = argv[0] if argv else "status"
    arg = argv[1] if len(argv) > 1 else None
    mute = load_mute()

    if cmd == "off":
        mute["global"] = True
        save_mute(mute)
        print("🥊 The Corner is off. `on` to resume.")
    elif cmd == "on":
        mute["global"] = False
        save_mute(mute)
        print("🥊 The Corner is back on.")
    elif cmd == "mute" and arg:
        techs = set(mute.get("techniques") or [])
        techs.add(arg)
        mute["techniques"] = sorted(techs)
        save_mute(mute)
        print(f"🥊 Muted: {arg}")
    elif cmd == "unmute" and arg:
        techs = set(mute.get("techniques") or [])
        techs.discard(arg)
        mute["techniques"] = sorted(techs)
        save_mute(mute)
        print(f"🥊 Unmuted: {arg}")
    elif cmd == "mirror":
        print(_mirror())
    elif cmd == "status":
        g = "OFF (global mute)" if mute.get("global") else "on"
        muted = ", ".join(mute.get("techniques") or []) or "none"
        print(f"🥊 The Corner: {g} · muted techniques: {muted}\n")
        print(_mirror())
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
