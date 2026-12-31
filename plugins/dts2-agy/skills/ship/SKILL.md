---
name: ship
description: "Old name for /dh:deliver, kept for one release. Runs /dh:deliver with the same arguments."
disable-model-invocation: true
---

# Ship — renamed to deliver

`/dh:ship` is now `/dh:deliver`. The name changed so it is not mixed up with Claude Code's built-in `/ship`, which commits and pushes by itself without this harness's review, receipt and policy gate.

Say once that the command is now `/dh:deliver`. Then run the `/dh:deliver` skill with the same `[base]` argument and follow it exactly. This alias will be removed in a later release.
