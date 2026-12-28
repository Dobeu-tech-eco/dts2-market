---
name: ship
description: "Old name for /dt:deliver, kept for one release. Runs /dt:deliver with the same arguments."
disable-model-invocation: true
---

> Directory edition: do not run bundled scripts or hooks, a package launcher, or a download piped into a shell. Do not read tokens or credential files from the machine. Carry out the step with Read, Edit, Grep, Glob, and git or gh, and write the files the step names. Do not install outside skills: where a step says to install one, use it only if it is already installed, and otherwise do that work yourself.

# Ship — renamed to deliver

`/dt:ship` is now `/dt:deliver`. The name changed so it is not mixed up with Claude Code's built-in `/ship`, which commits and pushes by itself without this harness's review, receipt and policy gate.

Say once that the command is now `/dt:deliver`. Then run the `/dt:deliver` skill with the same `[base]` argument and follow it exactly. This alias will be removed in a later release.
