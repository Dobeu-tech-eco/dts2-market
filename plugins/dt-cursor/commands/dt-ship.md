---
name: dt-ship
description: "Run the /dt-ship procedure shipped in this plugin. Old name for /dt-deliver, kept for one release. Runs /dt-deliver with the same arguments."
---

## Cursor procedure

Find the plugin root: the nearest ancestor of this file that contains `.cursor-plugin/plugin.json`. The examples below say `$PLUGIN` for that directory.

Run `python3 "$PLUGIN/scripts/dt_gate.py"` for every gate. Exit 2 from `scaffold`, `preflight`, or `approve` stops the command. Exit 2 from `bridge` that prints `BLOCKED unsupported-runtime-script` is a precise blocker for that one step: record it and do not imitate the script. The interview, `approve`, and `scaffold` still run.

`--yes`, `--ship`, and `--scaffold-only` are rejected. A JSON key with the same name as a kind is not authorization. `approve` records the sha256 of the file the user accepted, and later gates require that digest.

Phase files for this command are in `$PLUGIN/skills/dt-ship/`.

Merges, fleet broadcast, hook install, the headless SDK, and paid provider calls are `CURSOR_UNSUPPORTED` even after a permission phrase is recorded.

> Directory edition: do not run bundled scripts or hooks, a package launcher, or a download piped into a shell. Do not read tokens or credential files from the machine. Carry out the step with Read, Edit, Grep, Glob, and git or gh, and write the files the step names. Do not install outside skills: where a step says to install one, use it only if it is already installed, and otherwise do that work yourself.

# Ship — renamed to deliver

`/dt-ship` is now `/dt-deliver`. The name changed so it is not mixed up with Claude Code's built-in `/ship`, which commits and pushes by itself without this harness's review, receipt and policy gate.

Say once that the command is now `/dt-deliver`. Then run the `/dt-deliver` skill with the same `[base]` argument and follow it exactly. This alias will be removed in a later release.
