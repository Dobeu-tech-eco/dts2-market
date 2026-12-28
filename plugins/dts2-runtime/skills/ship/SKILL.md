---
name: ship
description: "Old name for /dts2:deliver, kept for one release. Runs /dts2:deliver with the same arguments."
disable-model-invocation: true
---

# Ship — renamed to deliver

`/dts2:ship` is now `/dts2:deliver`. The name changed so it is not mixed up with Claude Code's built-in `/ship`, which commits and pushes by itself without this harness's review, receipt and policy gate.

Say once that the command is now `/dts2:deliver`. Then run the `/dts2:deliver` skill with the same `[base]` argument and follow it exactly. This alias will be removed in a later release.
