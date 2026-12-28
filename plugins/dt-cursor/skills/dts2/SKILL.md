---
name: dts2
description: "Run a dts2 harness command in Cursor. Use when the user invokes /dts2 or names a /dts2-<command> procedure. Setup scaffolds only after an end-state approval. Run stops at the plan and ship gates."
disable-model-invocation: true
---

# dts2

DTS2: Init to Ship Auto Agent Orchestrator. Dobeu Tech Solutions LLC. MIT.

Invoke the matching skill. Each one is a procedure, not an index entry.

- `/dts2-action-items`
- `/dts2-ask-expert`
- `/dts2-autopilot`
- `/dts2-check-in`
- `/dts2-composio`
- `/dts2-cooldown`
- `/dts2-deliver`
- `/dts2-dpp`
- `/dts2-dpp-full`
- `/dts2-evolve`
- `/dts2-feature`
- `/dts2-find-skills`
- `/dts2-fleet`
- `/dts2-fullauto`
- `/dts2-gtm`
- `/dts2-incidents`
- `/dts2-knowledge`
- `/dts2-learn`
- `/dts2-loop`
- `/dts2-machine-prep`
- `/dts2-model`
- `/dts2-onboard`
- `/dts2-pr-sweep`
- `/dts2-repo-sweep`
- `/dts2-run`
- `/dts2-sdk`
- `/dts2-setup`
- `/dts2-ship`
- `/dts2-steer`

Start with `/dts2-setup` when `.harness/end-state.md` is missing. `/dts2-check-in` only reads. `/dts2-run` plans and builds only after `dt_gate.py` accepts the approvals. Merges, fleet broadcast, hook install, the headless SDK, and paid provider calls stay unexecuted.
