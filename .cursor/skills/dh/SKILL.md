---
name: dh
description: "Run a dh harness command in Cursor. Use when the user invokes /dh or names a /dh-<command> procedure. Setup scaffolds only after an end-state approval. Run stops at the plan and ship gates."
disable-model-invocation: true
---

# dh

DTS2: Init to Ship Auto Agent Orchestrator. Dobeu Tech Solutions LLC. MIT.

Invoke the matching skill. Each one is a procedure, not an index entry.

- `/dh-action-items`
- `/dh-ask-expert`
- `/dh-autopilot`
- `/dh-check-in`
- `/dh-composio`
- `/dh-cooldown`
- `/dh-deliver`
- `/dh-dpp`
- `/dh-dpp-full`
- `/dh-evolve`
- `/dh-feature`
- `/dh-find-skills`
- `/dh-fleet`
- `/dh-fullauto`
- `/dh-gtm`
- `/dh-incidents`
- `/dh-knowledge`
- `/dh-learn`
- `/dh-loop`
- `/dh-machine-prep`
- `/dh-model`
- `/dh-onboard`
- `/dh-pr-sweep`
- `/dh-repo-sweep`
- `/dh-run`
- `/dh-sdk`
- `/dh-setup`
- `/dh-ship`
- `/dh-steer`

Start with `/dh-setup` when `.harness/end-state.md` is missing. `/dh-check-in` only reads. `/dh-run` plans and builds only after `dt_gate.py` accepts the approvals. Merges, fleet broadcast, hook install, the headless SDK, and paid provider calls stay unexecuted.
