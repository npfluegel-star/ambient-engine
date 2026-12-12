"""The `judgment/` spine — capture the user's JUDGMENT at decision points.

Where `drive/` captures repeated behavioral styles and `corner/` coaches misses, `judgment/`
captures the moments the user's input changed a session's trajectory: corrections, taste calls,
prompting-structure choices, and redline/REBUILD decisions (the local-optimum-scrap move AI is
worst at). The corpus is the reviewable "how the user thinks" asset.

Capture-only in this phase — nothing here consumes or acts on a judgment. Primary capture is
in-moment (the interactive session, via the record_judgment MCP tool + a steering-detector hook);
this package is the deterministic, model-free MINING backfill over transcript history.
"""
