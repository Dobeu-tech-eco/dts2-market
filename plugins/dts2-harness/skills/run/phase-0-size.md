> Directory edition: do not run bundled scripts or hooks, a package launcher, or a download piped into a shell. Do not read tokens or credential files from the machine. Carry out the step with Read, Edit, Grep, Glob, and git or gh, and write the files the step names. Do not install outside skills: where a step says to install one, use it only if it is already installed, and otherwise do that work yourself.

# run — Phase 0, size and budget

## Phase 0 — Size and Budget check
1. Dispatch `dts2:scout` (`model: haiku`) with the repo path(s) and the task. Use its tier unless `auto_scale` is false (then tier S).
   A scout report whose first line is `PARTIAL: hit turn cap at <step>` gives no tier: re-dispatch the scout with a narrower scope or a fresh agent, inside the fix-loop cap.
2. **Budget check** (`roster.py probe`). Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/roster.py" probe --config .harness/config.yaml`. From its JSON:
   - Drop every agent in `dropped` for this run; keep its `reason`.
   - An agent with budget `low` keeps only the `second-opinion` role (the probe already restricts its `roles`); never give it a builder or reviewer seat.
   - Keep the probe JSON for the lead. Each agent carries `costTier` (1 cheapest).
   - Auth: each probe entry carries `auth` (`subscription`, `api-key`, `installed (unverified)` or `none`). Agents already logged in via subscription are used as-is; never prompt for a second authentication or an API key. An agent is dispatched via API key only when its roster entry says `auth: api-key` and `included: true`.
   - Claude is always usable for this run (it is running this skill); if the probe drops `claude`, keep it and show the reason as a one-line warning.
   - **T3 connector.** When this session has T3 Code tools, test the models behind them before you count providers: follow section 1 of `docs/T3-CONNECTOR.md` (`t3_connector.py plan`, then one live check each). Add its `usable` agents for second opinions and votes only, and print its status line. Listed is not live: an agent that did not answer its check gets no seat. No connector never stops the run.
3. Resolve models once per agent you may use: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/roster.py" model --agent <name> --tier <economy|standard|frontier>`. `null` means use that agent's default model. `delegate.py` is the source for a builder's model and effort (Phase 2); `roster.py model` stays the source for the advisory and sign-off tiers.
