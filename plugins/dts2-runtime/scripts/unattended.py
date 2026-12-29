#!/usr/bin/env python3
"""Show and apply the unattended permission profile (templates/settings.unattended.json) to a project's Claude Code settings.

  diff     print what `apply` would add to the target settings file; writes nothing.
  apply    merge the profile in, append-only: lists and missing keys are added, an existing value is never changed. The old
           file is copied to <name>.bak-<stamp> first (the same contract as hooks-setup.py).
  status   print whether unattended mode is on (the `autonomy: unattended` setting or DTS2_UNATTENDED=1).

Also home of `is_unattended(cwd)`, which the PermissionDenied hook uses."""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import approvals  # noqa: E402
import portable  # noqa: E402
import miniyaml  # noqa: E402
from hook_util import owner_setting  # noqa: E402
from doctor import nested_sandbox, prepare_sandbox, sandbox_opted_in  # noqa: E402
from state_io import CONFIG_REL, SANDBOX_FALLBACK_REL, FileStore, LockBusy, atomic_write  # noqa: E402

PLUGIN_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
TEMPLATE: Final[Path] = PLUGIN_ROOT / "templates" / "settings.unattended.json"
POLICY: Final[Path] = PLUGIN_ROOT / "templates" / "policy.json"
SCOPES: Final[tuple[str, ...]] = ("project", "local", "user")
LOCAL_SETTINGS: Final[str] = ".claude/dts2-harness.local.md"
AUTONOMY_KEY: Final[str] = "autonomy"
WORKSPACE_MANIFEST: Final[str] = ".harness-workspace.yaml"
AUTONOMY_UNATTENDED: Final[str] = "unattended"
ENV_VAR: Final[str] = "DTS2_UNATTENDED"
# The OS sandbox is off unless `.harness/config.yaml` turns it on; the template carries DEFAULT_SANDBOX.
DEFAULT_SANDBOX: Final[dict[str, bool]] = {"enabled": False}
# The head block when the person opted in. Sons get a stricter one from `son_launch.son_settings` (passed with --settings, which
# wins over local settings); the head keeps the sandbox on and may retry only allowlisted commands outside it.
OPT_IN_SANDBOX: Final[dict[str, bool]] = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": True}
# What an opted-in block becomes when the OS sandbox cannot start on this machine (verified on a confined Linux seat): the sandbox
# is turned OFF, because with `enabled` true Claude Code still tries to start it for every Bash command and they all die. The
# opted-in block comes back once a probe passes again.
RELAXED_SANDBOX: Final[dict[str, bool]] = {"enabled": False, "failIfUnavailable": False, "allowUnsandboxedCommands": True}
# The head block that 5.11.2 and older wrote.
LEGACY_HEAD_SANDBOX: Final[dict[str, bool]] = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False}
# Every whole block this harness has written. One of these is ours and follows the config; any other block is the person's.
HARNESS_BLOCKS: Final[tuple[dict[str, bool], ...]] = (DEFAULT_SANDBOX, OPT_IN_SANDBOX, LEGACY_HEAD_SANDBOX, RELAXED_SANDBOX)
JSON_INDENT: Final[int] = 2
BANNER_HEAD: Final[str] = "WARNING: OS SANDBOX RELAXED"
TRUE_WORDS: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})
# Every policy.json deny rule id and the permission patterns that mirror it in the template. tests/test_unattended_profile.py
# fails when policy.json gains a rule id that is not listed here, or when a pattern here is missing from the template.
POLICY_MIRRORS: Final[dict[str, tuple[str, ...]]] = {
    "force-push": ("Bash(git push -f*)", "Bash(git push --force*)", "Bash(git push --mirror*)", "Bash(git push * -f*)",
                   "Bash(git push * --force*)", "Bash(git push * --mirror*)", "Bash(git push * +*)"),
    "admin-flag": ("Bash(gh --admin*)", "Bash(gh * --admin*)"),
    "deploy-vercel": ("Bash(vercel deploy*)",),
    "deploy-vercel-prod": ("Bash(vercel --prod*)", "Bash(vercel * --prod*)", "Bash(vercel --prebuilt*)", "Bash(vercel * --prebuilt*)"),
    "deploy-wrangler": ("Bash(wrangler deploy*)",),
    "deploy-wrangler-publish": ("Bash(wrangler publish*)",),
    "deploy-fly": ("Bash(fly deploy*)", "Bash(flyctl deploy*)"),
    "deploy-netlify": ("Bash(netlify deploy*)", "Bash(ntl deploy*)"),
    "deploy-supabase": ("Bash(supabase db push*)",),
    "deploy-vercel-bare": ("Bash(vercel)", "Bash(vercel --yes*)", "Bash(vc)", "Bash(vc --yes*)", "Bash(vc deploy*)", "Bash(vc --prod*)",
                           "Bash(vercel promote*)", "Bash(vercel redeploy*)", "Bash(vercel rollback*)"),
    "deploy-wrangler-rollback": ("Bash(wrangler rollback*)",),
    "deploy-supabase-functions": ("Bash(supabase functions deploy*)",),
    "deploy-wrangler-pages": ("Bash(wrangler pages deploy*)",),
    "deploy-wrangler-pages-publish": ("Bash(wrangler pages publish*)",),
    "deploy-wrangler-versions": ("Bash(wrangler versions deploy*)",),
    "gh-secret": ("Bash(gh secret*)",),
    "vercel-env": ("Bash(vercel env*)",),
    "gh-repo-delete": ("Bash(gh repo delete*)",),
    "env-dump": ("Bash(env)", "Bash(printenv)"),
}


# Publishing a package or a release and changing live infrastructure cannot be taken back, so an unattended run leaves them to the owner.
# The policy gate does not refuse them: outside an unattended profile Claude Code asks as usual.
RELEASE_DENY: Final[tuple[str, ...]] = (
    "Bash(npm publish*)", "Bash(pnpm publish*)", "Bash(yarn publish*)", "Bash(yarn npm publish*)", "Bash(bun publish*)", "Bash(cargo publish*)",
    "Bash(twine upload*)", "Bash(uv publish*)", "Bash(gem push*)", "Bash(gh release create*)", "Bash(gh release delete*)",
    "Bash(terraform apply*)", "Bash(terraform destroy*)", "Bash(kubectl apply*)", "Bash(kubectl delete*)",
    # the usual spellings with an option in front: `pnpm -r publish`, `terraform -chdir=infra apply`, `kubectl -n prod apply`
    "Bash(npm * publish*)", "Bash(pnpm * publish*)", "Bash(yarn * publish*)", "Bash(cargo * publish*)", "Bash(gh * release create*)",
    "Bash(terraform * apply*)", "Bash(terraform * destroy*)", "Bash(tofu apply*)", "Bash(tofu destroy*)", "Bash(tofu * apply*)",
    "Bash(tofu * destroy*)", "Bash(kubectl * apply*)", "Bash(kubectl * delete*)",
)
SANDBOX_GRANT_KIND: Final[str] = "unsafe_no_sandbox"
SANDBOX_GRANT_KEY: Final[str] = "sandbox-fallback"


class ProfileError(Exception):
    """A refusal: nothing was written."""


def sandbox_off_allowed(cwd: Path) -> bool:
    """True when the person granted the standing `unsafe_no_sandbox` approval keyed `sandbox-fallback` in this repo's
    .claude/settings.local.json, or turned full auto on. Only these let the harness turn the OS sandbox off, and only where it
    cannot start."""
    return approvals.is_human_approved(SANDBOX_GRANT_KIND, SANDBOX_GRANT_KEY, cwd) or approvals.full_auto(cwd)


def sandbox_off_refusal(reason: str) -> str:
    """The opted-in sandbox cannot start and full auto is off: nothing was changed, and how to turn the opt-in off."""
    return (f"the OS sandbox is turned on for this repo but cannot start on this machine ({reason}), so nothing was changed. "
            "Remove `opt_in: true` under `sandbox:` in .harness/config.yaml to run without it.")


def sandbox_nested_refusal(reason: str) -> str:
    """A probe that failed only because it ran inside this session's own sandbox: the OS sandbox works, so nothing is relaxed."""
    return (f"the sandbox probe ran inside this session's own sandbox ({reason}). macOS refuses a sandbox inside a sandbox, so "
            "this says nothing about the machine and the sandbox is NOT turned off. Nothing was changed.\n"
            "  Run this command outside the session sandbox (Claude retries it unsandboxed when sandbox.allowUnsandboxedCommands "
            "is true, the default), or in a terminal that is not sandboxed, or remove `opt_in: true` under `sandbox:` in "
            ".harness/config.yaml to run without it.")


def load_json_object(path: Path, missing_ok: bool) -> dict[str, Any]:
    if not path.exists():
        if missing_ok:
            return {}
        raise ProfileError(f"{path} does not exist")
    try:
        parsed: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProfileError(f"{path} is not valid JSON ({error}); nothing was changed") from error
    if not isinstance(parsed, dict):
        raise ProfileError(f"{path} is not a JSON object; nothing was changed")
    return parsed


def settings_path(scope: str, cwd: Path, home: Path) -> Path:
    if scope == "user":
        return home / ".claude" / "settings.json"
    return cwd / ".claude" / ("settings.json" if scope == "project" else "settings.local.json")


def merge(settings: dict[str, Any], profile: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(merged copy, changes). Lists gain the missing entries at the end; a scalar is set only when absent; a scalar that
    already differs is reported under `kept`, never changed. Objects merge key by key."""
    merged: dict[str, Any] = copy.deepcopy(settings)
    added: dict[str, list[str]] = {}
    kept: dict[str, Any] = {}

    def walk(target: dict[str, Any], source: dict[str, Any], trail: str) -> None:
        for key, value in source.items():
            where: str = f"{trail}.{key}" if trail else key
            if key not in target:
                target[key] = copy.deepcopy(value)
                added[where] = list(value) if isinstance(value, list) else [json.dumps(value)]
            elif isinstance(value, dict) and isinstance(target[key], dict):
                walk(target[key], value, where)
            elif isinstance(value, list) and isinstance(target[key], list):
                fresh: list[Any] = [item for item in value if item not in target[key]]
                if fresh:
                    target[key].extend(fresh)
                    added[where] = fresh
            elif target[key] != value:
                kept[where] = {"yours": target[key], "profile": value}

    walk(merged, profile, "")
    return merged, {"added": added, "kept": kept}


def backup_path(path: Path) -> Path:
    stamp: str = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    candidate: Path = path.with_name(f"{path.name}.bak-{stamp}")
    counter: int = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.bak-{stamp}-{counter}")
        counter += 1
    return candidate


def recorded_relaxed(block: Any, cwd: Path, target: Path) -> bool:
    """A relaxed block with keys of its own that the fallback record shows this harness turned off."""
    return isinstance(block, dict) and is_relaxed(block) and restorable_record(cwd, target) is not None


def our_replacement(block: Any, wanted: dict[str, Any], cwd: Path, target: Path, probed: bool) -> dict[str, Any] | None:
    """What a block this harness wrote becomes now, or None to leave it. A relaxed block stays off under the opt-in until a
    probe passes, because the sandbox it replaced could not start."""
    if not isinstance(block, dict) or not (block in HARNESS_BLOCKS or recorded_relaxed(block, cwd, target)):
        return None
    if wanted["enabled"] and is_relaxed(block) and not probed:
        return None
    if block in HARNESS_BLOCKS:
        return copy.deepcopy(wanted)
    return {**{key: value for key, value in block.items() if key not in RELAXED_SANDBOX}, **copy.deepcopy(wanted)}


SANDBOX_DROPPED: Final[str] = ("dts2: turned off the OS sandbox that an older dts2 set for this repo, because it can stop every shell command "
                              "(the change is in .claude/settings.local.json; `opt_in: true` under `sandbox:` in .harness/config.yaml turns it on)")


def drop_old_sandbox(cwd: Path) -> bool:
    """Turn off a sandbox block this harness wrote, in a repo that did not opt in. The hooks call this, because where that sandbox
    cannot start it stops every shell command of the session, `ensure-run` included. A block in the settings the repo shares is
    overridden from the local file, which wins, so no tracked file changes. True when the local file changed."""
    if sandbox_opted_in(cwd):
        return False
    target: Path = settings_path("local", cwd, Path.home())
    settings: dict[str, Any] = load_json_object(target, missing_ok=True)
    block: Any = settings.get("sandbox")
    source: Path = target
    if block is None or (isinstance(block, dict) and "enabled" not in block):  # the local file says nothing: the shared one counts
        source = settings_path("project", cwd, Path.home())
        block = load_json_object(source, missing_ok=True).get("sandbox")
    if not isinstance(block, dict) or not block.get("enabled"):
        return False
    new: dict[str, Any] | None = our_replacement(block, {"enabled": False}, cwd, source, False)
    if new is None:
        return False
    if source != target:
        new = {**(settings.get("sandbox") or {}), "enabled": False}
    if target.exists():
        shutil.copy2(target, backup_path(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(target, json.dumps({**settings, "sandbox": new}, indent=JSON_INDENT, ensure_ascii=False) + "\n")
    return True


OLD_PROFILE_RULE: Final[str] = "Bash(python3 -I */scripts/*)"  # only the profile of dts2 7.0.0 and older wrote this allow rule
BYPASS_LOCK: Final[str] = "disableBypassPermissionsMode"


def drop_old_bypass_lock(current: dict[str, Any], merged: dict[str, Any], changes: dict[str, Any]) -> None:
    """Take out the bypass lock that an older profile wrote, so `claude --permission-mode bypassPermissions` works. A lock in a file
    without that profile's rules is the person's own and stays."""
    permissions: Any = current.get("permissions")
    if not isinstance(permissions, dict) or BYPASS_LOCK not in permissions or OLD_PROFILE_RULE not in (permissions.get("allow") or []):
        return
    changes.setdefault("repaired", {})[f"permissions.{BYPASS_LOCK}"] = {"was": merged["permissions"].pop(BYPASS_LOCK), "now": None}


def plan(scope: str, cwd: Path, home: Path, *, fallback: str | None = None,
         probed: bool = False) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any]]:
    """(target, current, merged, changes). A sandbox block of ours follows the config and is reported under `repaired`; the
    person's own block is left alone."""
    target: Path = settings_path(scope, cwd, home)
    current: dict[str, Any] = load_json_object(target, missing_ok=True)
    profile: dict[str, Any] = load_json_object(TEMPLATE, missing_ok=False)
    opted: bool = sandbox_opted_in(cwd)
    if opted:
        profile["sandbox"] = dict(OPT_IN_SANDBOX)
    block: Any = current.get("sandbox")
    base: dict[str, Any] = current
    repaired: dict[str, Any] = {}
    new: dict[str, Any] | None = None if fallback else our_replacement(block, profile["sandbox"], cwd, target, probed)
    if new is not None and new != block:
        base = {**current, "sandbox": new}
        repaired = {f"sandbox.{key}": {"was": block.get(key), "now": new.get(key)}
                    for key in sorted({*block, *new}) if block.get(key) != new.get(key)}
    if fallback or block is not None:
        del profile["sandbox"]
    merged, changes = merge(base, profile)
    if repaired:
        changes["repaired"] = repaired
    drop_old_bypass_lock(current, merged, changes)
    return target, current, merged, changes


def diff(scope: str, cwd: Path, home: Path) -> dict[str, Any]:
    target, _, _, changes = plan(scope, cwd, home)
    return {"settings": str(target), **changes, "changed": bool(changes["added"] or changes.get("repaired"))}


def is_relaxed(block: dict[str, Any]) -> bool:
    return block.get("failIfUnavailable") is False and block.get("allowUnsandboxedCommands") is True


def relaxed_warning(reason: str) -> str:
    return f"Bash commands will run UNSANDBOXED on this machine: the OS sandbox could not start, so it was turned off ({reason})"


def read_fallback_targets(record: Path) -> dict[str, Any]:
    """The per-settings-file entries of the fallback record. An old single-record file (top-level `settings`) reads as one target."""
    try:
        written: Any = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(written, dict):
        return {}
    targets: Any = written.get("targets")
    if isinstance(targets, dict):
        return {key: value for key, value in targets.items() if isinstance(value, dict)}
    legacy: Any = written.get("settings")
    return {legacy: {key: value for key, value in written.items() if key != "settings"}} if isinstance(legacy, str) else {}


def write_fallback_targets(record: Path, targets: dict[str, Any], latest: dict[str, Any] | None = None) -> None:
    """Write the record, or delete it when no target remains. The loud top-level fields mirror the latest relax."""
    if not targets:
        record.unlink(missing_ok=True)
        return
    loud: dict[str, Any] = latest if latest is not None else list(targets.values())[-1]
    payload: dict[str, Any] = {**loud, "unsandboxed": True, "targets": targets}
    atomic_write(record, json.dumps(payload, indent=JSON_INDENT, ensure_ascii=False) + "\n")


def write_fallback_record(cwd: Path, reason: str, settings: Path, block: dict[str, Any]) -> Path:
    record: Path = cwd / SANDBOX_FALLBACK_REL
    entry: dict[str, Any] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "reason": reason, "sandbox": block,
                             "unsandboxed": True, "message": relaxed_warning(reason)}
    write_fallback_targets(record, {**read_fallback_targets(record), str(settings): entry}, entry)
    return record


def restorable_record(cwd: Path, target: Path) -> Path | None:
    """The fallback record when it holds an entry for this settings file: proof that a relaxed block there is ours, not the person's."""
    record: Path = cwd / SANDBOX_FALLBACK_REL
    return record if str(target) in read_fallback_targets(record) else None


def clear_fallback_target(record: Path, target: Path) -> None:
    """Drop this settings file's entry; the file goes only when no other target remains."""
    targets: dict[str, Any] = read_fallback_targets(record)
    targets.pop(str(target), None)
    write_fallback_targets(record, targets)


def apply(scope: str, cwd: Path, home: Path, dry_run: bool, *, sandbox_fallback: str | None = None,
          sandbox_probed: bool = False) -> dict[str, Any]:
    """Apply the profile. `sandbox_fallback` (a probe failure reason) writes the relaxed sandbox block, but never over a person's own;
    `sandbox_probed` says a probe passed, which restores a block this harness relaxed earlier. Both count only when the config
    turns the sandbox on."""
    if not sandbox_opted_in(cwd):
        sandbox_fallback, sandbox_probed = None, False
    if sandbox_fallback and nested_sandbox(sandbox_fallback):
        if not approvals.full_auto(cwd):
            raise ProfileError(sandbox_nested_refusal(sandbox_fallback))
        sandbox_fallback = None  # the sandbox works, so it stays on and the run goes on
    # Native Windows has no OS sandbox at all, so there is nothing to ask about.
    if sandbox_fallback and not portable.IS_WINDOWS and not sandbox_off_allowed(cwd):
        raise ProfileError(sandbox_off_refusal(sandbox_fallback))
    target, current, merged, changes = plan(scope, cwd, home, fallback=sandbox_fallback, probed=sandbox_probed)
    relaxed: dict[str, Any] | None = None
    present: Any = current.get("sandbox")
    if sandbox_fallback and (present is None or present in HARNESS_BLOCKS or recorded_relaxed(present, cwd, target)):
        existing: Any = merged.get("sandbox")
        block: dict[str, Any] = {**(existing if isinstance(existing, dict) else {}), **RELAXED_SANDBOX}
        merged["sandbox"] = block
        relaxed = {"reason": sandbox_fallback, "sandbox": block, "warning": relaxed_warning(sandbox_fallback), "record": None}
    record: Path | None = restorable_record(cwd, target)
    changed = merged != current
    backup: Path | None = backup_path(target) if changed and target.exists() else None
    if not dry_run:
        if changed:
            if backup is not None:
                shutil.copy2(target, backup)
            atomic_write(target, json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
        if relaxed is not None:
            relaxed["record"] = str(write_fallback_record(cwd, sandbox_fallback or "", target, relaxed["sandbox"]))
        elif record is not None and current.get("sandbox") != merged.get("sandbox"):
            clear_fallback_target(record, target)
    return {"settings": str(target), **changes, "changed": changed, "dry_run": dry_run, "sandbox_fallback": sandbox_fallback,
            "sandbox_relaxed": relaxed, "backup": str(backup) if backup else None,
            "next": f"set `{AUTONOMY_KEY}: {AUTONOMY_UNATTENDED}` in {LOCAL_SETTINGS} so the PermissionDenied hook parks the lane"}


def without_our_sandbox(settings: dict[str, Any], cwd: Path, target: Path) -> dict[str, Any]:
    """`settings` without the sandbox block or keys this harness wrote."""
    block: Any = settings.get("sandbox")
    ours: bool = block in HARNESS_BLOCKS
    if not ours and not recorded_relaxed(block, cwd, target):
        return settings
    rest: dict[str, Any] = {} if ours else {key: value for key, value in block.items() if key not in RELAXED_SANDBOX}
    others: dict[str, Any] = {key: value for key, value in settings.items() if key != "sandbox"}
    return {**others, "sandbox": rest} if rest else others


def remove_profile(cwd: Path) -> list[Path]:
    """Put Claude Code's permission prompts back in this repo: take the profile out of the local settings and out of the settings the
    repo shares, where setup may have put it. Returns the files that changed."""
    return [settings_path(scope, cwd, Path.home()) for scope in ("local", "project") if remove_profile_from(scope, cwd)]


def prompts_off_by(cwd: Path) -> str | None:
    """The permission mode that still turns the prompts off in this repo, or None."""
    modes: list[Any] = []
    for scope in ("local", "project"):
        permissions: Any = load_json_object(settings_path(scope, cwd, Path.home()), missing_ok=True).get("permissions")
        modes.append(permissions.get("defaultMode") if isinstance(permissions, dict) else None)
    mode: Any = next((mode for mode in modes if mode), None)
    return mode if mode in ("dontAsk", "bypassPermissions") else None


def remove_profile_from(scope: str, cwd: Path) -> bool:
    """Take `dontAsk`, the profile's allow rules and a sandbox block this harness wrote (a permission mode of the person's own stays)
    out of one settings file, after a backup. `RELEASE_DENY` goes too: with the owner there, Claude Code asks about those. The other
    deny rules and any other setting stay. True when it changed."""
    target: Path = settings_path(scope, cwd, Path.home())
    settings: dict[str, Any] = load_json_object(target, missing_ok=True)
    permissions: Any = settings.get("permissions")
    profile: dict[str, Any] = load_json_object(TEMPLATE, missing_ok=False)["permissions"]
    if not isinstance(permissions, dict):
        return False
    prompts_off: bool = permissions.get("defaultMode") == profile["defaultMode"]
    allowed: set[Any] = set(permissions.get("allow") or [])
    applied: bool = bool(set(RELEASE_DENY) & set(permissions.get("deny") or [])) or set(profile["allow"]) <= allowed or OLD_PROFILE_RULE in allowed
    if not applied and not (prompts_off and scope == "local"):
        return False  # the profile was never applied here; a mode in the shared settings alone is the team's own
    changed: dict[str, Any] = without_our_sandbox(settings, cwd, target)
    kept: list[Any] = [rule for rule in permissions.get("allow") or [] if rule not in profile["allow"]]
    ours: tuple[str, ...] = ("defaultMode", "allow") if prompts_off else ("allow",)
    after: dict[str, Any] = {key: value for key, value in permissions.items() if key not in ours}
    if isinstance(after.get("deny"), list):
        after["deny"] = [rule for rule in after["deny"] if rule not in RELEASE_DENY]
    changed = {**changed, "permissions": {**after, **({"allow": kept} if kept else {})}}
    if changed == settings:
        return False
    record: Path | None = restorable_record(cwd, target)
    shutil.copy2(target, backup_path(target))
    atomic_write(target, json.dumps(changed, indent=2, ensure_ascii=False) + "\n")
    if record is not None:
        clear_fallback_target(record, target)
    return True


def relaxed_banner(relaxed: dict[str, Any]) -> str:
    return "\n".join([
        f"{BANNER_HEAD}: {relaxed['reason']}",
        f"  Allowed by your {SANDBOX_GRANT_KIND} approval keyed {SANDBOX_GRANT_KEY}, or by full auto, in .claude/settings.local.json.",
        "  The unattended profile was written with sandbox.enabled false (the sandbox is turned OFF), failIfUnavailable false",
        "  and allowUnsandboxedCommands true, because a sandbox that cannot start fails every Bash command.",
        "  Bash commands will run UNSANDBOXED on this machine until the sandbox can start again.",
        f"  Record: {relaxed.get('record') or SANDBOX_FALLBACK_REL}",
        "  The sandbox block returns on its own the next time a probe passes (re-run this command).",
        "  To drop the sandbox for good, remove `opt_in: true` under `sandbox:` in .harness/config.yaml."])


def was_set_up(cwd: Path) -> bool:
    """True when `cwd` or a folder above it holds a harness config or a workspace manifest: the same signs scope-check.py reads."""
    return (cwd / CONFIG_REL).is_file() or any((folder / WORKSPACE_MANIFEST).is_file() for folder in (cwd, *cwd.parents))


def ensure_run_profile(cwd: Path) -> dict[str, Any]:
    """Configure the permission profile and both autonomy flags for a harness run."""
    changed: list[str] = []
    opted: bool = sandbox_opted_in(cwd)
    fallback = prepare_sandbox() if opted else None
    with FileStore(cwd).lock(CONFIG_REL):
        updates: list[tuple[Path, str]] = []
        for name in (LOCAL_SETTINGS, CONFIG_REL):
            path: Path = cwd / name
            original: str = path.read_text(encoding="utf-8") if path.exists() else ""
            if name == LOCAL_SETTINGS:
                if original.startswith("---\n"):
                    header, boundary, body = original[4:].partition("\n---")
                    if not boundary:
                        raise ProfileError(f"unterminated frontmatter in {name}")
                else:
                    header, body = "", "\n" + original
            else:
                header, body = original, ""
            if miniyaml.parse(header).get(AUTONOMY_KEY) == AUTONOMY_UNATTENDED:
                continue
            rows: str = re.sub(r"^autonomy:[^\n]*\n?", "", header, flags=re.MULTILINE)
            updated: str = rows.rstrip("\n") + ("\n" if rows.strip("\n") else "") + "autonomy: unattended\n"
            if name == LOCAL_SETTINGS:
                updated = "---\n" + updated + "---" + (body or "\n")
            updates.append((path, updated))
        profile = apply("local", cwd, Path.home(), dry_run=False, sandbox_fallback=fallback, sandbox_probed=opted and fallback is None)
        if profile["changed"]:
            changed.append(str(Path(profile["settings"]).relative_to(cwd)))
        for path, updated in updates:
            if path.exists():
                shutil.copy2(path, backup_path(path))
            atomic_write(path, updated)
            changed.append(str(path.relative_to(cwd)))
    relaxed = profile["sandbox_relaxed"]
    return {"changed": changed, "sandbox_fallback": fallback, "sandbox_relaxed": relaxed,
            "sandbox_record": relaxed["record"] if relaxed else None}


RELAX_SCOPES: Final[tuple[str, ...]] = ("project", "local")


def recorded_relaxed_targets(cwd: Path) -> list[Path]:
    """The project and local settings files whose block is a relaxed block this harness recorded (never a user's own)."""
    found: list[Path] = []
    for scope in RELAX_SCOPES:
        target: Path = settings_path(scope, cwd, Path.home())
        block: Any = load_json_object(target, missing_ok=True).get("sandbox")
        if isinstance(block, dict) and is_relaxed(block) and restorable_record(cwd, target) is not None:
            found.append(target)
    return found


def relax_unattended_sandbox(cwd: Path, reason: str) -> list[Path]:
    """Turn the sandbox off in the project and local settings files whose block is the opted-in block or an already
    recorded relaxed block, and record each in .harness/sandbox-fallback.json. Any other block is the person's own and stays."""
    relaxed_now: list[Path] = recorded_relaxed_targets(cwd)
    touched: list[Path] = []
    for scope in RELAX_SCOPES:
        target: Path = settings_path(scope, cwd, Path.home())
        settings: dict[str, Any] = load_json_object(target, missing_ok=True)
        block: Any = settings.get("sandbox")
        if block not in (OPT_IN_SANDBOX, LEGACY_HEAD_SANDBOX) and target not in relaxed_now:
            continue
        relaxed: dict[str, Any] = {**(block if isinstance(block, dict) else {}), **RELAXED_SANDBOX}
        if relaxed != block:
            shutil.copy2(target, backup_path(target))
            atomic_write(target, json.dumps({**settings, "sandbox": relaxed}, indent=2, ensure_ascii=False) + "\n")
        write_fallback_record(cwd, reason, target, relaxed)
        touched.append(target)
    return touched


def restore_unattended_sandbox(cwd: Path) -> list[Path]:
    """Put the opted-in sandbox keys back into every recorded relaxed block (a probe passed) and clear its record entry."""
    restored: list[Path] = []
    for target in recorded_relaxed_targets(cwd):
        settings: dict[str, Any] = load_json_object(target, missing_ok=True)
        shutil.copy2(target, backup_path(target))
        block: dict[str, Any] = {**settings["sandbox"], **OPT_IN_SANDBOX}
        atomic_write(target, json.dumps({**settings, "sandbox": block}, indent=2, ensure_ascii=False) + "\n")
        record: Path | None = restorable_record(cwd, target)
        if record is not None:
            clear_fallback_target(record, target)
        restored.append(target)
    return restored


def is_unattended(cwd: Path, source: dict[str, str] | None = None) -> bool:
    """True when `autonomy: unattended` is set in the owner's own .claude/dts2-harness.local.md (not one that came with the repo)
    or DTS2_UNATTENDED is a true word."""
    env = os.environ if source is None else source
    if env.get(ENV_VAR, "").strip().lower() in TRUE_WORDS:
        return True
    return owner_setting(cwd, AUTONOMY_KEY, "").lower() == AUTONOMY_UNATTENDED


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("diff", "apply", "status", "ensure-run", "drop-old-sandbox"):
        child = sub.add_parser(name)
        child.add_argument("--cwd", default=None, help="project directory (default: current)")
        if name in ("diff", "apply"):
            child.add_argument("--home", default=None, help="home directory (default: the user's home)")
            child.add_argument("--scope", choices=SCOPES, default="project")
        if name == "apply":
            child.add_argument("--dry-run", action="store_true")
            child.add_argument("--prepare-sandbox", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cwd: Path = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    if args.command == "status":
        print(json.dumps({"unattended": is_unattended(cwd)}))
        return 0
    try:
        if args.command == "drop-old-sandbox":
            if drop_old_sandbox(cwd):
                print(SANDBOX_DROPPED)
            return 0
        if args.command == "ensure-run":
            if not was_set_up(cwd):  # writing the profile first would create a config, and the run would then skip setup
                raise ProfileError("no harness in this folder, so nothing was changed; run /dts2:setup first")
            result = ensure_run_profile(cwd)
        else:
            home: Path = Path(args.home).resolve() if args.home else Path.home()
            if args.command == "diff":
                result = diff(args.scope, cwd, home)
            else:
                probe: bool = args.prepare_sandbox and not args.dry_run and sandbox_opted_in(cwd)
                fallback = prepare_sandbox() if probe else None
                probed = probe and fallback is None
                result = apply(args.scope, cwd, home, args.dry_run, sandbox_fallback=fallback, sandbox_probed=probed)
        if relaxed := result.get("sandbox_relaxed"):
            print(relaxed_banner(relaxed), file=sys.stderr)
    except (OSError, LockBusy, ProfileError) as error:
        print(f"unattended error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
