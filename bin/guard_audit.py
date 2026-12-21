#!/usr/bin/env python3
"""Check Orca prechecks, documentation changes and daily runtime state."""

from __future__ import annotations

import argparse
from collections import Counter
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from check_bot_manuals import check_docs, check_runtime, load_config, selected_bots
from check_bot_memory import check_bot
from guard_tasks import postcheck

DEFAULT_STATE = "~/.local/state/orca-bot-manual-guard/latest.json"


def prefix(config, name, query, advisory=False, config_file=None):
    selected_bots(config, name)
    if not query.strip() or not query.isprintable():
        raise ValueError("invalid task")
    hook = Path(config.get("automation_hook", "~/.local/bin/orca-bot-manual-hook")).expanduser()
    if not hook.is_absolute():
        raise ValueError("expected absolute hook path")
    args = [str(hook), "--bot=" + name, "--task=" + query]
    if config_file:
        args.extend(["--config", str(config_file.expanduser().resolve())])
    if advisory or (config.get("advisory_pattern") and re.search(config["advisory_pattern"], query)):
        # A missing hook must not block a safety job. Its original command
        # follows the subshell and keeps its own status and output.
        return (
            "(" + shlex.join(args + ["--advisory"]) + " || printf '%s\\n' 'guard: advisory unavailable' >&2)"
        )
    return shlex.join(args)


def newly_found(issues, previous):
    # New facts at the top of MEMORY.md move older line numbers. Preserve
    # multiplicity but avoid re-notifying every older entry on each insert.
    def key(issue):
        return tuple(sorted((k, v) for k, v in issue.items() if k != "line"))

    known = Counter(map(key, previous))
    new = []
    for issue in issues:
        fingerprint = key(issue)
        if known[fingerprint]:
            known[fingerprint] -= 1
        else:
            new.append(issue)
    return new


def coverage(config, config_file=None):
    target = ["--environment", "local"] if config.get("auto_onboard") else []
    command = [str(Path(config["orca_cli"]).expanduser()), "automations", "list", *target, "--json"]
    payload = json.loads(
        subprocess.check_output(command, timeout=20, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    )
    rows = payload["result"]["automations"]
    if payload.get("ok") is not True or not isinstance(rows, list):
        raise ValueError("invalid inventory")
    owners = {}
    for bot in config["bots"]:
        identity = Path(config["root"]) / bot["path"] / "bot.json"
        local = json.loads(identity.read_text(encoding="utf-8"))
        if local["name"] != bot["name"] or not local["id"] or local["id"] in owners:
            raise ValueError("invalid identity")
        owners[local["id"]] = bot
    stats = {"total": 0, "covered": 0, "enabled": 0, "advisory": 0}
    issues = []
    for row in rows:
        if config.get("auto_onboard"):
            from guard_onboard import local_job

            if not local_job(row):
                continue
        if not row.get("bot"):
            continue
        owner = owners.get(row["bot"]["botId"])
        if owner is None:
            if config.get("all_bots"):
                issues.append(dict(code="unknown-owner", automation=row["id"]))
            continue
        stats["total"] += 1
        stats["enabled"] += int(row["enabled"])
        entry = dict(bot=owner["name"], automation=row["id"])
        advisory = row["id"] in config.get("advisory_ids", [])
        if config.get("advisory_pattern") and re.search(config["advisory_pattern"], row["name"]):
            advisory = True
        stats["advisory"] += int(advisory)
        expected = prefix(config, owner["name"], row["name"], advisory, config_file)
        actual = (row.get("precheck") or {}).get("command") or ""
        if actual == expected or (
            actual.startswith(expected + " && ") and actual[len(expected) + 4 :].strip()
        ):
            stats["covered"] += 1
        else:
            issues.append(dict(code="wrong-or-missing-hook", **entry))
        allowed = owner.get("automation_agents")
        if allowed and row["enabled"] and row.get("agentId") not in allowed:
            issues.append(dict(code="unexpected-automation-agent", **entry))
    if not stats["total"]:
        issues.append(dict(code="empty-inventory"))
    return stats, issues


def collect(config, config_file, since):
    findings = [dict(code="manual", detail=e) for e in check_docs(config, None)]
    for bot in config["bots"]:
        name = bot["name"]
        base = Path(config["root"]) / bot["path"]
        if config.get("memory_check"):
            for issue in check_bot(
                name,
                base,
                stale_days=config.get("memory_stale_days", 90),
                manual_name=config.get("manual_name", "BOT_MANUAL.md"),
                memory_links=bot.get("memory_links"),
            ):
                path = Path(issue.path)
                if path.is_absolute():
                    path = path.relative_to(base) if base in path.parents else Path(path.name)
                findings.append(
                    dict(bot=name, code=issue.code, path=str(path), line=issue.line, severity=issue.severity)
                )
        for issue in postcheck(base, since):
            if issue["code"] == "review-file-docs":
                issue["modified_ns"] = (base / issue["path"]).stat().st_mtime_ns
            findings.append(dict(bot=name, **issue))
        for index, check in enumerate(bot.get("audit_checks", []), 1):
            target = (base / check["path"]).resolve()
            if (
                base.resolve() not in target.parents
                or not target.is_file()
                or not re.search(check["pattern"], target.read_text(encoding="utf-8"), re.M)
            ):
                findings.append(dict(bot=name, code="source-drift", check=index))
    try:
        stats, gaps = coverage(config, config_file)
        findings.extend(gaps)
    except (KeyError, TypeError, OSError, ValueError, subprocess.SubprocessError):
        stats = None
        findings.append(dict(code="inventory-unavailable"))
    return stats, findings


def save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        stage = Path(f.name)
    try:
        stage.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def audit(config, args):
    state = Path(config.get("audit_state", DEFAULT_STATE)).expanduser()
    old = {}
    if args.scheduled and state.exists():
        old = json.loads(state.read_text(encoding="utf-8"))
    now = time.time()
    today = dt.date.fromtimestamp(now).isoformat()
    since = min(now - 86400, old.get("timestamp", now))
    onboard = {}
    if args.scheduled and config.get("auto_onboard"):
        try:
            from guard_onboard import reconcile

            onboard = reconcile(args.config, apply=True)
            config = load_config(args.config)
        except Exception:
            onboard = {"issues": [{"code": "onboarding-unavailable"}]}
    stats, issues = collect(config, args.config, since)
    issues.extend(onboard.get("issues", []))
    runtime = old.get("runtime", {})
    if args.strict or (
        args.scheduled
        and (runtime.get("date") != today or onboard.get("registered") or onboard.get("archived"))
    ):
        runtime = dict(date=today, errors=check_runtime(config, None))
    issues.extend(dict(code="runtime", detail=e) for e in runtime.get("errors", []))
    new = newly_found(issues, old.get("findings", []))
    result = dict(timestamp=now, coverage=stats, runtime=runtime, findings=issues, new=new)
    if onboard:
        result["onboarding"] = onboard
    if args.scheduled:
        save(state, result)
        # Orca runs the reporting prompt only when the precheck exits 0.
        if new:
            print(json.dumps({"new_count": len(new), "codes": sorted({i["code"] for i in new})}))
        return 0 if new else 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    blocking = {
        "manual",
        "runtime",
        "wrong-or-missing-hook",
        "source-drift",
        "inventory-unavailable",
        "empty-inventory",
        "unknown-owner",
        "unexpected-automation-agent",
    }
    return 3 if any(i["code"] in blocking or i.get("severity") == "error" for i in issues) else 0


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("--config", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--scheduled", action="store_true")
    mode.add_argument("--prefix", action="store_true")
    mode.add_argument("--json", action="store_true", help="read-only audit (default)")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--bot")
    parser.add_argument("--task")
    parser.add_argument("--advisory", action="store_true")
    args = parser.parse_args()
    if (
        args.config
        and args.config.expanduser().resolve()
        == Path("~/.config/orca-bot-manual-guard/config.json").expanduser().resolve()
    ):
        args.config = None
    if args.prefix:
        if not (args.bot and args.task) or args.strict:
            parser.error("--prefix requires --bot and --task, without --strict")
    elif args.bot or args.task or args.advisory:
        parser.error("bot/task/advisory flags require --prefix")
    try:
        config = load_config(args.config)
        if args.prefix:
            print(prefix(config, args.bot, args.task, args.advisory, args.config))
            return 0
        return audit(config, args)
    except Exception:
        if args.scheduled:
            print('{"error":"audit-unavailable"}')
            return 0
        print("guard: audit unavailable, check configuration, inventory and access", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
