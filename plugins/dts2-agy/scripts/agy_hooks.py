#!/usr/bin/env python3
"""Antigravity lifecycle hook dispatcher for the dh harness plugin.

Translates Antigravity camelCase protojson hook events (`SessionStart`,
`PreInvocation`, `PreToolUse`, `PostToolUse`, `Stop`) into calls against the
harness Python scripts and emits strict camelCase protojson on stdout.

Invariant: this entrypoint ALWAYS prints valid JSON for the requested event and
exits 0 on every code path (including parse/runtime failures), so cross-platform
hooks.json chains (`python3 -I ... || python -I ...`) never double-execute on
Unix while still falling through cleanly to `python` on Windows.

Usage: agy_hooks.py <SessionStart|PreInvocation|PreToolUse|PostToolUse|Stop>
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Final

_HERE: Final[Path] = Path(__file__).resolve().parent
PLUGIN_ROOT: Final[Path] = _HERE.parent
SCRIPTS_DIR: Final[Path] = PLUGIN_ROOT / "scripts" if _HERE.name == "hooks" else _HERE
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import hook_util  # noqa: E402
import miniyaml  # noqa: E402
import state_io  # noqa: E402

ENCODING: Final[str] = "utf-8"
EVENTS: Final[frozenset[str]] = frozenset({
    "SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop",
})
SHELL_TOOLS: Final[frozenset[str]] = frozenset({"run_command", "Bash"})
AGENT_TOOLS: Final[frozenset[str]] = frozenset({"invoke_subagent", "send_message", "Agent", "SendMessage"})
FILE_TOOL_MAP: Final[dict[str, str]] = {
    "view_file": "Read",
    "write_to_file": "Write",
    "replace_file_content": "Edit",
    "multi_replace_file_content": "MultiEdit",
    "grep_search": "Grep",
    "find_by_name": "Glob",
    "list_dir": "Glob",
    "read_url_content": "WebFetch",
    "search_web": "WebSearch",
}
TOOL_NAME_MAP: Final[dict[str, str]] = {
    "run_command": "Bash",
    "invoke_subagent": "Agent",
    "send_message": "SendMessage",
    **FILE_TOOL_MAP,
}
ARG_KEY_MAP: Final[tuple[tuple[str, str], ...]] = (
    ("CommandLine", "command"),
    ("Cwd", "cwd"),
    ("AbsolutePath", "file_path"),
    ("TargetFile", "file_path"),
    ("SearchPath", "path"),
    ("DirectoryPath", "path"),
    ("Prompt", "prompt"),
    ("Message", "message"),
    ("Url", "url"),
    ("Query", "query"),
    ("Subagents", "subagents"),
)
MAX_LESSONS_DEFAULT: Final[int] = 5
MAX_OPEN_ITEMS: Final[int] = 5
UNTRUSTED_MAX_CHARS: Final[int] = 4000
CONTEXT_GUARD_TOOL_CALLS: Final[int] = 250
CONTEXT_GUARD_MB: Final[int] = 12
FULL_AUTO_RE: Final[re.Pattern[str]] = re.compile(r"(?:^|\s)/dh:fullauto(?:\s|$)", re.IGNORECASE)
ROADMAP_WORD_RE: Final[re.Pattern[str]] = re.compile(r"\b(?:lock|approv)", re.IGNORECASE)
MERGE_WORD_RE: Final[re.Pattern[str]] = re.compile(r"\bmerge\b", re.IGNORECASE)
SUBPROCESS_TIMEOUT_S: Final[int] = 15
PR_RECEIPT_TIMEOUT_S: Final[int] = 30
STOP_TIMEOUT_S: Final[int] = 25


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _default_output(event: str) -> dict[str, Any]:
    if event == "PreToolUse":
        return {"decision": "allow"}
    if event == "Stop":
        return {"decision": "allow"}
    return {}


def _read_stdin_json() -> dict[str, Any] | None:
    try:
        raw: str = sys.stdin.read()
    except OSError:
        return None
    if not raw.strip():
        return {}
    try:
        parsed: Any = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _resolve_cwd(payload: dict[str, Any]) -> Path:
    raw: Any = payload.get("cwd")
    if isinstance(raw, str) and raw.strip():
        p = Path(raw)
        if p.exists():
            return p.resolve()
    workspaces: Any = payload.get("workspacePaths")
    if isinstance(workspaces, list):
        for entry in workspaces:
            if isinstance(entry, str) and entry.strip():
                p = Path(entry)
                if p.exists():
                    return p.resolve()
    return Path.cwd().resolve()


def _read_settings(project: Path) -> dict[str, str]:
    path: Path = project / hook_util.SETTINGS_FILE
    if not path.is_file():
        return {}
    try:
        data: Any = miniyaml.parse_frontmatter(path.read_text(encoding=ENCODING))
    except (OSError, UnicodeDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    from_repo: bool = hook_util.settings_from_repo(project)
    out: dict[str, str] = {}
    for key, value in data.items():
        if not isinstance(key, str):
            continue
        if from_repo and key in hook_util.SAFETY_FIELDS:
            continue
        if isinstance(value, bool):
            out[key] = "true" if value else "false"
        elif value is not None:
            out[key] = str(value).strip()
    return out


def _setting(settings: dict[str, str], key: str, default: str) -> str:
    val: str = settings.get(key, "")
    return val if val else default


def _setting_int(settings: dict[str, str], key: str, default: int) -> int:
    raw: str = _setting(settings, key, str(default))
    return int(raw) if raw.isdigit() and int(raw) > 0 else default


def _run_script(
    script_name: str,
    args: list[str],
    *,
    cwd: Path,
    stdin_text: str | None = None,
    timeout: int = SUBPROCESS_TIMEOUT_S,
) -> subprocess.CompletedProcess[str] | None:
    script: Path = SCRIPTS_DIR / script_name
    if not script.is_file():
        return None
    try:
        return subprocess.run(
            [sys.executable, "-I", str(script), *args],
            cwd=str(cwd),
            input=stdin_text,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _system_steps(messages: list[str]) -> dict[str, Any]:
    cleaned: list[str] = [m.strip() for m in messages if m and m.strip()]
    if not cleaned:
        return {}
    return {
        "injectSteps": [
            {"systemMessage": {"systemMessage": msg}}
            for msg in cleaned
        ]
    }


def _pending_notice_path(payload: dict[str, Any], project: Path) -> Path:
    conv: str = str(payload.get("conversationId") or "default")
    digest: str = hashlib.sha256(f"{project}:{conv}".encode(ENCODING)).hexdigest()[:16]
    data_dir: str = os.environ.get("PLUGIN_DATA", "").strip()
    if data_dir:
        base = Path(data_dir) / "pending-notices"
    else:
        base = Path.home() / ".gemini" / "cache" / "dh-hooks" / "pending-notices"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{digest}.json"


def _queue_notice(payload: dict[str, Any], project: Path, message: str) -> None:
    if not message.strip():
        return
    try:
        path = _pending_notice_path(payload, project)
        existing: list[str] = []
        if path.is_file():
            try:
                loaded: Any = json.loads(path.read_text(encoding=ENCODING))
                if isinstance(loaded, list):
                    existing = [str(item) for item in loaded if isinstance(item, str)]
            except (OSError, ValueError):
                existing = []
        if message not in existing:
            existing.append(message)
        state_io.atomic_write(path, json.dumps(existing, ensure_ascii=False))
    except OSError:
        pass


def _flush_notices(payload: dict[str, Any], project: Path) -> list[str]:
    try:
        path = _pending_notice_path(payload, project)
        if not path.is_file():
            return []
        raw: str = path.read_text(encoding=ENCODING)
        path.unlink(missing_ok=True)
        loaded: Any = json.loads(raw)
        if isinstance(loaded, list):
            return [str(item) for item in loaded if isinstance(item, str) and item.strip()]
    except (OSError, ValueError):
        pass
    return []


def normalize_tool_call(payload: dict[str, Any]) -> tuple[str, str, dict[str, Any], Path]:
    """Extract AGY tool name, mapped Claude tool name, normalized tool_input, and effective cwd."""
    tool_call: Any = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        tool_call = {}
    agy_name: str = str(tool_call.get("name") or payload.get("tool_name") or "")
    raw_args: Any = tool_call.get("args")
    if not isinstance(raw_args, dict):
        raw_args = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    normalized: dict[str, Any] = dict(raw_args)
    for src, dst in ARG_KEY_MAP:
        if src in raw_args and dst not in normalized:
            normalized[dst] = raw_args[src]
    # Preserve nested subagent prompt text for plant/dry-run inspection.
    if agy_name == "invoke_subagent" and isinstance(raw_args.get("Subagents"), list):
        prompts: list[str] = []
        roles: list[str] = []
        for entry in raw_args["Subagents"]:
            if isinstance(entry, dict):
                if isinstance(entry.get("Prompt"), str):
                    prompts.append(entry["Prompt"])
                if isinstance(entry.get("TypeName"), str):
                    roles.append(entry["TypeName"])
        if prompts and "prompt" not in normalized:
            normalized["prompt"] = "\n\n".join(prompts)
        if roles and "subagent_type" not in normalized:
            normalized["subagent_type"] = ",".join(roles)
    claude_name: str = TOOL_NAME_MAP.get(agy_name, agy_name)
    cwd: Path = _resolve_cwd(payload)
    arg_cwd: Any = normalized.get("cwd")
    if isinstance(arg_cwd, str) and arg_cwd.strip() and Path(arg_cwd).exists():
        cwd = Path(arg_cwd).resolve()
    return agy_name, claude_name, normalized, cwd


def _extract_claude_deny(stdout_text: str) -> str | None:
    if not stdout_text.strip():
        return None
    for line in stdout_text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data: Any = json.loads(line)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        hso: Any = data.get("hookSpecificOutput")
        if isinstance(hso, dict) and hso.get("permissionDecision") == "deny":
            return str(hso.get("permissionDecisionReason") or "blocked by dh safety hook")
        if data.get("decision") == "block":
            return str(data.get("reason") or "blocked by dh safety hook")
    return None


def _extract_additional_context(stdout_text: str) -> str | None:
    if not stdout_text.strip():
        return None
    stripped: str = stdout_text.strip()
    if stripped.startswith("{"):
        try:
            data: Any = json.loads(stripped)
        except ValueError:
            return stripped
        if isinstance(data, dict):
            hso: Any = data.get("hookSpecificOutput")
            if isinstance(hso, dict) and isinstance(hso.get("additionalContext"), str):
                return hso["additionalContext"]
            if isinstance(data.get("systemMessage"), str):
                return data["systemMessage"]
            return None
    return stripped


def _handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    cwd: Path = _resolve_cwd(payload)
    project: Path = hook_util.project_dir(cwd)
    settings: dict[str, str] = _read_settings(project)
    messages: list[str] = []

    # Optional auto-sync (only present in the generated Antigravity surface).
    auto_sync = SCRIPTS_DIR / "auto_sync.py"
    if auto_sync.is_file():
        res = _run_script("auto_sync.py", [], cwd=PLUGIN_ROOT, stdin_text="{}", timeout=12)
        if res and res.stdout.strip():
            try:
                parsed: Any = json.loads(res.stdout)
                if isinstance(parsed, dict):
                    for step in parsed.get("injectSteps", []):
                        sm = step.get("systemMessage", {}) if isinstance(step, dict) else {}
                        text = sm.get("systemMessage", "") if isinstance(sm, dict) else ""
                        if text:
                            messages.append(str(text))
            except ValueError:
                pass

    if _setting(settings, "enabled", "true") != "true":
        return _system_steps(messages)

    # Lessons, open state items, and open action items (fenced as untrusted content).
    if _setting(settings, "lessons_inject", "true") == "true":
        blocks: list[str] = []
        lessons_path: Path = state_io.harness_path(project, "lessons.md")
        state_path: Path = project / state_io.STATE_MD_REL
        action_path: Path = project / state_io.ACTION_ITEMS_REL
        if lessons_path.is_file():
            max_lessons: int = _setting_int(settings, "lessons_max", MAX_LESSONS_DEFAULT)
            scoped = _run_script("scope-check.py", ["--lessons", str(project)], cwd=project, timeout=4)
            found: str = ""
            if scoped and scoped.returncode == 0 and scoped.stdout.strip():
                try:
                    lessons_list: Any = json.loads(scoped.stdout).get("lessons", [])
                    if isinstance(lessons_list, list):
                        found = "\n".join(str(x) for x in lessons_list[-max_lessons:])
                except ValueError:
                    found = ""
            if not found:
                try:
                    lines = [
                        ln for ln in lessons_path.read_text(encoding=ENCODING, errors="replace").splitlines()
                        if ln.startswith("- ")
                    ]
                    found = "\n".join(lines[-max_lessons:])
                except OSError:
                    found = ""
            if found:
                blocks.append("dts2-harness lessons for this repo (apply when relevant):\n" + found)
        if state_path.is_file():
            res = _run_script("hook_util.py", ["open-items", str(state_path), str(MAX_OPEN_ITEMS)], cwd=project, timeout=4)
            if res and res.stdout.strip():
                blocks.append("dts2-harness state (open items):\n" + res.stdout.strip())
        if action_path.is_file():
            res = _run_script(
                "hook_util.py", ["open-action-items", str(action_path), str(MAX_OPEN_ITEMS)], cwd=project, timeout=4
            )
            if res and res.stdout.strip():
                blocks.append("dts2-harness action items (open):\n" + res.stdout.strip())
        if blocks:
            raw_state: str = "\n\n".join(blocks)
            wrapped = _run_script(
                "council.py",
                ["wrap", "-", "--source", "dts2-harness session state", "--max-chars", str(UNTRUSTED_MAX_CHARS)],
                cwd=project,
                stdin_text=raw_state,
                timeout=4,
            )
            if wrapped and wrapped.returncode == 0 and wrapped.stdout.strip():
                messages.append(wrapped.stdout.strip())

    # Cooldowns note.
    cool = _run_script("cooldowns.py", ["session-note"], cwd=project, timeout=4)
    if cool and cool.stdout.strip():
        messages.append(cool.stdout.strip())

    # Fleet registration (best effort).
    if _setting(settings, "fleet", "true") == "true":
        fleet_payload = json.dumps({
            "session_id": str(payload.get("conversationId") or ""),
            "cwd": str(project),
            "hook_event_name": "SessionStart",
        })
        fleet = _run_script("fleet.py", ["hook", "SessionStart"], cwd=project, stdin_text=fleet_payload, timeout=5)
        if fleet and fleet.stdout.strip():
            ctx = _extract_additional_context(fleet.stdout)
            if ctx:
                messages.append(ctx)

    return _system_steps(messages)


def _handle_pre_invocation(payload: dict[str, Any]) -> dict[str, Any]:
    cwd: Path = _resolve_cwd(payload)
    project: Path = hook_util.project_dir(cwd)
    settings: dict[str, str] = _read_settings(project)
    if _setting(settings, "enabled", "true") != "true":
        return {}

    messages: list[str] = []
    # Always flush any queued PostToolUse warnings (e.g. context-guard) on the next model call.
    messages.extend(_flush_notices(payload, project))

    # Turn-level prompt hooks run ONLY on invocationNum == 0 (start of user turn).
    inv_num: Any = payload.get("invocationNum", 0)
    if inv_num != 0:
        return _system_steps(messages)

    user_text: Any = payload.get("lastUserInput")
    if not isinstance(user_text, str) or not user_text.strip():
        return _system_steps(messages)

    claude_prompt_payload: dict[str, Any] = {
        "prompt": user_text,
        "cwd": str(project),
        "session_id": str(payload.get("conversationId") or ""),
        "source": str(payload.get("source") or ""),
    }
    # Reject machine/subagent prompts before any approval grant or intake capture.
    is_machine: bool = hook_util.machine_prompt(claude_prompt_payload, anywhere=True)
    prompt_json: str = json.dumps(claude_prompt_payload)

    # 1. Prompt intake (only when harness config or runs exist).
    if _setting(settings, "intake", "true") == "true" and (
        (project / state_io.CONFIG_REL).exists() or (project / state_io.RUNS_REL).exists()
    ):
        res = _run_script("intake.py", ["hook", "--root", str(project)], cwd=project, stdin_text=prompt_json, timeout=5)
        if res and res.stdout.strip():
            ctx = _extract_additional_context(res.stdout)
            if ctx:
                messages.append(ctx)

    # 2. Roadmap lock / fullauto grant (strictly typed owner turns only).
    if not is_machine and (FULL_AUTO_RE.search(user_text) or ROADMAP_WORD_RE.search(user_text)):
        has_end_state: bool = (project / state_io.END_STATE_REL).is_file()
        if has_end_state or hook_util.opted_in(project):
            res = _run_script(
                "approvals.py", ["--repo", str(project), "grant-from-prompt"],
                cwd=project, stdin_text=prompt_json, timeout=5,
            )
            if res and res.stdout.strip():
                ctx = _extract_additional_context(res.stdout)
                if ctx:
                    messages.append(ctx)

    # 3. Typed chat PR merge approval or withdrawal (strictly typed owner turns only).
    if not is_machine and _setting(settings, "merge_from_chat", "true") == "true":
        has_existing: bool = False
        if not MERGE_WORD_RE.search(user_text):
            try:
                import merge_approval  # noqa: PLC0415
                has_existing = bool(merge_approval.typed_keys(merge_approval.approval_root(project)))
            except Exception:
                has_existing = False
        if MERGE_WORD_RE.search(user_text) or has_existing:
            res = _run_script(
                "merge_approval.py", ["--repo", str(project), "grant"],
                cwd=project, stdin_text=prompt_json, timeout=20,
            )
            if res and res.stdout.strip():
                ctx = _extract_additional_context(res.stdout)
                if ctx:
                    messages.append(ctx)

    return _system_steps(messages)


def _handle_pre_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    agy_name, claude_name, tool_input, cwd = normalize_tool_call(payload)
    project: Path = hook_util.project_dir(cwd)
    settings: dict[str, str] = _read_settings(project)
    if _setting(settings, "enabled", "true") != "true":
        return {"decision": "allow"}

    claude_payload: str = json.dumps({
        "tool_name": claude_name,
        "tool_input": tool_input,
        "cwd": str(cwd),
        "session_id": str(payload.get("conversationId") or ""),
    })

    # Shell commands: merge-guard -> policy-gate -> spawn-dry-run -> merge-approval plant.
    if agy_name in SHELL_TOOLS:
        if _setting(settings, "merge_guard", "true") == "true":
            res = _run_script("guard.py", ["--mode", "merge", "--cwd", str(cwd)], cwd=project, stdin_text=claude_payload)
            if res:
                reason = _extract_claude_deny(res.stdout)
                if reason:
                    return {"decision": "deny", "reason": reason}

        if _setting(settings, "policy_gate", "true") == "true":
            res = _run_script("policy_gate.py", ["--cwd", str(cwd)], cwd=project, stdin_text=claude_payload)
            if res:
                reason = _extract_claude_deny(res.stdout)
                if reason:
                    return {"decision": "deny", "reason": reason}

        cmd_str: str = str(tool_input.get("command") or "")
        if "--dry-run" in cmd_str:
            res = _run_script("spawn_dry_run.py", [], cwd=project, stdin_text=claude_payload)
            if res:
                reason = _extract_claude_deny(res.stdout)
                if reason:
                    return {"decision": "deny", "reason": reason}

        if _setting(settings, "merge_from_chat", "true") == "true":
            res = _run_script("merge_approval.py", ["--repo", str(project), "plant"], cwd=project, stdin_text=claude_payload)
            if res:
                reason = _extract_claude_deny(res.stdout)
                if reason:
                    return {"decision": "deny", "reason": reason}
        return {"decision": "allow"}

    # File and web tools: per-agent policy gate when DTS2_AGENT is set.
    if agy_name in FILE_TOOL_MAP:
        if os.environ.get("DTS2_AGENT") and _setting(settings, "policy_gate", "true") == "true":
            res = _run_script("policy_gate.py", ["--cwd", str(cwd)], cwd=project, stdin_text=claude_payload)
            if res:
                reason = _extract_claude_deny(res.stdout)
                if reason:
                    return {"decision": "deny", "reason": reason}
        return {"decision": "allow"}

    # Subagent / messaging / MCP tools: merge-approval plant guard + optional spawn_dry_run.
    if agy_name in AGENT_TOOLS or agy_name.startswith("mcp__"):
        if _setting(settings, "merge_from_chat", "true") == "true":
            res = _run_script("merge_approval.py", ["--repo", str(project), "plant"], cwd=project, stdin_text=claude_payload)
            if res:
                reason = _extract_claude_deny(res.stdout)
                if reason:
                    return {"decision": "deny", "reason": reason}
        if agy_name in AGENT_TOOLS and _setting(settings, "spawn_dry_run", "false") == "true":
            res = _run_script("spawn_dry_run.py", ["--agent-dry-run"], cwd=project, stdin_text=claude_payload)
            if res:
                reason = _extract_claude_deny(res.stdout)
                if reason:
                    return {"decision": "deny", "reason": reason}
        return {"decision": "allow"}

    return {"decision": "allow"}


def _handle_post_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    agy_name, claude_name, tool_input, cwd = normalize_tool_call(payload)
    project: Path = hook_util.project_dir(cwd)
    settings: dict[str, str] = _read_settings(project)
    if _setting(settings, "enabled", "true") != "true":
        return {}

    claude_payload: str = json.dumps({
        "tool_name": claude_name,
        "tool_input": tool_input,
        "cwd": str(cwd),
        "session_id": str(payload.get("conversationId") or ""),
        "transcript_path": str(payload.get("transcriptPath") or ""),
    })

    # 1. PR receipt enforcement on `gh pr create|edit` or `gh api .../pulls` (AGY has no tool stdout; pr_receipt resolves via gh pr view).
    if agy_name in SHELL_TOOLS and not os.environ.get("DTS2_SON"):
        cmd: str = str(tool_input.get("command") or "")
        if "gh pr " in cmd or ("gh api " in cmd and "/pulls" in cmd):
            _run_script("pr_receipt.py", [], cwd=project, stdin_text=claude_payload, timeout=PR_RECEIPT_TIMEOUT_S)

    # 2. Context guard: save warning for next PreInvocation (PostToolUse does not accept injectSteps).
    if _setting(settings, "context_guard", "true") == "true" and hook_util.opted_in(project):
        tool_limit: int = _setting_int(settings, "context_guard_tool_calls", CONTEXT_GUARD_TOOL_CALLS)
        mb_limit: int = _setting_int(settings, "context_guard_mb", CONTEXT_GUARD_MB)
        guard_args: list[str] = ["--tool-calls", str(tool_limit), "--mb", str(mb_limit)]
        if _setting(settings, "context_guard_stop", "false") == "true":
            guard_args.append("--stop")
        res = _run_script("context-guard.py", guard_args, cwd=project, stdin_text=claude_payload, timeout=5)
        if res and res.stdout.strip():
            ctx = _extract_additional_context(res.stdout)
            if ctx:
                _queue_notice(payload, project, ctx)

    # 3. Fleet heartbeat (best effort).
    if _setting(settings, "fleet", "true") == "true":
        _run_script("fleet.py", ["hook", "PostToolUse"], cwd=project, stdin_text=claude_payload, timeout=5)

    # PostToolUse strictly allows only {} or {"overwriteResult": "..."}.
    return {}


def _handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    cwd: Path = _resolve_cwd(payload)
    project: Path = hook_util.project_dir(cwd)
    settings: dict[str, str] = _read_settings(project)
    if _setting(settings, "enabled", "true") != "true":
        return {"decision": "allow"}

    # Always refresh handoff in opted-in repos.
    if hook_util.opted_in(project):
        _run_script("handoff-write.py", [str(project)], cwd=project, timeout=10)

    continuation_active: bool = bool(payload.get("continuationActive"))
    # Fleet Stop check (handoff/pause broadcasts can ask to continue once).
    if _setting(settings, "fleet", "true") == "true":
        fleet_payload = json.dumps({
            "session_id": str(payload.get("conversationId") or ""),
            "cwd": str(project),
            "stop_hook_active": continuation_active,
        })
        fleet = _run_script("fleet.py", ["hook", "Stop"], cwd=project, stdin_text=fleet_payload, timeout=5)
        if not continuation_active and fleet and fleet.stdout.strip():
            reason = _extract_claude_deny(fleet.stdout)
            if reason:
                return {"decision": "continue", "reason": reason}

    # Optional stop checks block (only when explicitly enabled and not already continuing).
    if (
        not continuation_active
        and _setting(settings, "stop_checks", "true") == "true"
        and _setting(settings, "stop_checks_block", "false") == "true"
        and not os.environ.get("DTS2_SON")
        and not os.environ.get("DTS2_SON_BRANCH_PREFIX")
    ):
        checks_sh: Path = project / state_io.CHECKS_SH_REL
        if checks_sh.is_file() and (project / hook_util.SETTINGS_FILE).is_file() and not hook_util.settings_from_repo(project):
            try:
                proc = subprocess.run(
                    ["bash", str(checks_sh)],
                    cwd=str(project),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=STOP_TIMEOUT_S,
                    check=False,
                )
                if proc.returncode != 0:
                    tail = (proc.stdout + "\n" + proc.stderr).strip()[-1500:]
                    return {
                        "decision": "continue",
                        "reason": f"dts2-harness stop checks are red; fix before stopping:\n{tail}",
                    }
            except (OSError, subprocess.SubprocessError):
                pass

    return {"decision": "allow"}


def dispatch(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Dispatch a single Antigravity hook event and return strict camelCase protojson."""
    if event == "SessionStart":
        return _handle_session_start(payload)
    if event == "PreInvocation":
        return _handle_pre_invocation(payload)
    if event == "PreToolUse":
        return _handle_pre_tool_use(payload)
    if event == "PostToolUse":
        return _handle_post_tool_use(payload)
    if event == "Stop":
        return _handle_stop(payload)
    return _default_output(event)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    event: str = args[0] if args else ""
    try:
        payload: dict[str, Any] | None = _read_stdin_json()
        if payload is None:
            _emit(_default_output(event))
            return 0
        if not event and isinstance(payload.get("hookEventName"), str):
            event = payload["hookEventName"]
        result: dict[str, Any] = dispatch(event, payload)
        _emit(result)
    except BaseException:
        # Hard exit-0 invariant: fail open with valid protojson so `python3 ... || python ...` never double-runs.
        try:
            _emit(_default_output(event))
        except BaseException:
            pass
    return 0


if __name__ == "__main__":
    _t0 = time.monotonic()  # keep time imported for future timing diagnostics
    raise SystemExit(main())
