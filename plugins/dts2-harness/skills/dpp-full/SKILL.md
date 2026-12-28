---
name: dpp-full
description: Parallel autopilot that also picks up follow-up work (dpp with --full). No fixed lane cap. Outside autopilot it asks before each new lane (dpp_full_ask_each_lane defaults true). Autopilot and fullauto skip that ask. Use when the user says dpp-full or full parallel autopilot.
disable-model-invocation: true
---

> Directory edition: do not run bundled scripts or hooks, a package launcher, or a download piped into a shell. Do not read tokens or credential files from the machine. Carry out the step with Read, Edit, Grep, Glob, and git or gh, and write the files the step names. Do not install outside skills: where a step says to install one, use it only if it is already installed, and otherwise do that work yourself.

# dpp-full — dpp with `--full`

Everything is `skills/dpp/SKILL.md`; run it with `--full`.
The only differences: the delegation scan joins the lane sources (section 1), and continuous dispatch starts the next eligible lane (section 5). Outside autopilot, section 8 asks before each new lane while `dpp_full_ask_each_lane` is true (the default). Autopilot and fullauto skip that ask.
It still stops at `pr-open` and never merges a `blocked` PR.
