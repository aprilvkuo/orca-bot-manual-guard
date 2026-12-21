#!/usr/bin/env python3
"""Reconcile local Orca Bot manuals and prechecks. Default to a read-only preview."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import quote

from check_bot_manuals import _string, _unique_keys, check_docs, load_config
from check_bot_memory import check_bot
from guard_scaffold import plan_documents
from guard_jobs import apply_job, plan_job, was_advisory

DEFAULT = "~/.config/orca-bot-manual-guard/config.json"
START, END = "<!-- guard:bots:start -->", "<!-- guard:bots:end -->"


def local_cli(config):
    cli = str(Path(config["orca_cli"]).expanduser())

    def call(*args):
        out = subprocess.run(
            [cli, *args, "--environment", "local", "--json"],
            timeout=15,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if out.returncode:
            raise RuntimeError("Orca unavailable")
        data = json.loads(out.stdout)
        if data.get("ok") is not True or not isinstance(data.get("result"), dict):
            raise ValueError("invalid Orca response")
        return data["result"]

    return call


def local_job(row):
    return (
        bool(row.get("bot"))
        and row.get("executionTargetType", "local") == "local"
        and row.get("executionTargetId", "local") in (None, "local")
        and row.get("schedulerOwner", "local_host_service") in (None, "local_host_service")
    )


def inventory(call, root):
    rows = call("bot", "list")["bots"]
    jobs = call("automations", "list")["automations"]
    if not isinstance(rows, list) or not rows or not isinstance(jobs, list):
        raise ValueError("incomplete inventory")
    if any(not _string(j.get("id")) for j in jobs) or len({j["id"] for j in jobs}) != len(jobs):
        raise ValueError("invalid automation inventory")
    known = {}
    names = set()
    for row in rows:
        if any(not _string(row.get(k)) for k in ("id", "name", "agent")):
            raise ValueError("missing bot identity")
        if row["id"] in known or row["name"].casefold() in names:
            raise ValueError("ambiguous bot identity")
        known[row["id"]] = row
        names.add(row["name"].casefold())
    homes = {}
    for path in sorted(root.iterdir()):
        meta = path / "bot.json"
        if (
            path.is_symlink()
            or not path.is_dir()
            or path.name.startswith(".")
            or meta.is_symlink()
            or not meta.is_file()
        ):
            continue
        try:
            info = json.loads(meta.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
        except (ValueError, OSError):
            continue
        if not isinstance(info, dict) or not _string(info.get("id")):
            continue
        ident = info["id"]
        if ident in homes:
            raise ValueError("duplicate local Bot ID")
        if ident in known and all(known[ident][k] == info.get(k) for k in ("name", "agent")):
            homes[ident] = path.name
    return known, homes, [j for j in jobs if local_job(j)]


def registry(config, known, homes, jobs, report):
    """Archive when the CLI, local identity file and owned jobs agree."""
    root = Path(config["root"])
    owners = {j["bot"]["botId"] for j in jobs}
    active = []
    archive = list(config.get("archived_bots", []))
    for bot in config["bots"]:
        old = bot.get("id")
        meta = root / bot["path"] / "bot.json"
        if (
            old
            and old not in known
            and old not in owners
            and not os.path.lexists(meta)
            and bot["path"] not in homes.values()
        ):
            report["archived"].append(bot["name"])
            archive.append(bot)
        else:
            active.append(bot)
    allowed = {}
    docs = {}
    for ident, row in known.items():
        name = row["name"]
        path = homes.get(ident)
        matches = [
            b
            for b in active + archive
            if b.get("id") == ident or b["path"] == path or b["name"].casefold() == name.casefold()
        ]
        if not path or len(matches) > 1:
            report["issues"].append(dict(code="onboard-identity", bot=name))
            continue
        bot = matches[0] if matches else dict(id=ident, name=name, path=path)
        if bot["path"] != path or bot["name"] != name or bot.get("id", ident) != ident:
            report["issues"].append(dict(code="onboard-conflict", bot=name))
            continue
        try:
            missing = plan_documents(config, bot, row)
        except (ValueError, OSError, RuntimeError):
            report["issues"].append(dict(code="onboard-documents", bot=name))
            continue
        if bot not in active:
            if bot in archive:
                archive.remove(bot)
            active.append(bot)
            report["registered"].append(name)
        if not bot.get("id"):
            bot["id"] = ident
            report["pinned"].append(name)
        allowed[ident] = bot
        docs.update(missing)
    if not active:
        raise ValueError("empty registry")
    for bot in active:
        if bot.get("id") not in known:
            report["issues"].append(dict(code="onboard-not-listed", bot=bot["name"]))
    config["bots"] = active
    if archive or "archived_bots" in config:
        config["archived_bots"] = archive
    report["documents"] = len(docs)
    return allowed, docs


def index_update(config):
    root = Path(config["root"])
    rel = Path(config["onboard_index"])
    path = root / rel
    if (
        rel.is_absolute()
        or ".." in rel.parts
        or len(rel.parts) != 2
        or path.resolve() != path
        or path.name not in ("INDEX.md", "BOT_MANUAL_INDEX.md")
    ):
        raise ValueError("invalid index path")
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("missing index")
    original = path.read_bytes()
    text = original.decode("utf-8")
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) > text.index(END):
        raise ValueError("index markers missing")
    entries = []
    for bot in config["bots"]:
        target = root / bot["path"] / config.get("manual_name", "BOT_MANUAL.md")
        relative = quote(os.path.relpath(target, path.parent))
        label = bot["name"].replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        entries.append(f"- [{label}]({relative})")
    updated = (
        text.partition(START)[0] + START + "\n" + "\n".join(entries) + "\n" + END + text.partition(END)[2]
    )
    return path, original, updated.encode("utf-8")


def replace(path, old, data):
    if path.resolve() != path:
        raise ValueError("linked destination")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        stage = Path(f.name)
    try:
        stage.write_bytes(data)
        if old is None:
            os.link(stage, path)  # exclusive, never replace an existing manual
        else:
            if path.read_bytes() != old or path.stat().st_nlink != 1:
                raise RuntimeError("concurrent document edit")
            stage.chmod(path.stat().st_mode & 0o777)
            os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


@contextmanager
def exclusive(path, apply):
    if not apply:
        yield
        return
    fd = os.open(path.with_name(".guard-onboard.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def valid_bot(config, bot):
    base = Path(config["root"]) / bot["path"]
    if check_docs(config, bot["name"]):
        return False
    if not config.get("memory_check"):
        return True
    return not any(
        i.severity == "error"
        for i in check_bot(
            bot["name"],
            base,
            stale_days=config.get("memory_stale_days", 90),
            manual_name=config.get("manual_name", "BOT_MANUAL.md"),
            memory_links=bot.get("memory_links"),
        )
    )


def commit_files(changes, config_path, config, affected):
    done = []
    created = []
    try:
        for path, original, data in changes:
            if not path.parent.exists():
                path.parent.mkdir(mode=0o700)
                created.append(path.parent)
            replace(path, original, data)
            done.append((path, original, data))
        if load_config(config_path) != config:
            raise ValueError("configuration verification failed")
        for bot in affected:
            if check_docs(config, bot["name"]):
                raise ValueError("incomplete manual")
    except Exception:
        for path, old, new in reversed(done):
            if path.is_symlink() or not path.is_file() or path.read_bytes() != new:
                continue
            if old is None:
                path.unlink()
            else:
                replace(path, new, old)
        for directory in reversed(created):
            if directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()
        raise


def persist_backup(path, changes, edits):
    folder = path.parent / "onboarding-backups"
    if folder.is_symlink():
        raise ValueError("linked backups")
    folder.mkdir(mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix="sync-", dir=folder))
    details = {"files": [], "jobs": []}
    for n, (target, original, data) in enumerate(changes):
        details["files"].append(dict(path=str(target), created=original is None))
        if original is not None:
            replace(backup / ("old-" + str(n)), None, original)
    for row, pc in edits:
        details["jobs"].append(dict(id=row["id"], old=row.get("precheck"), new=pc))
    replace(backup / "manifest.json", None, json.dumps(details, ensure_ascii=False, indent=2).encode())
    return backup.name


def reconcile(config_file=None, *, apply=False, create=None):
    if create is not None:
        from guard_create import _parse

        options, _, _ = _parse(create)
        if not apply:
            raise ValueError("creation requires apply mode")
    default = Path(DEFAULT).expanduser().resolve()
    path = (config_file or default).expanduser().absolute()
    if path.is_symlink():
        raise ValueError("linked configuration")
    path = path.resolve()
    option = None if path == default else path
    with exclusive(path, apply):
        original = path.read_bytes()
        raw = json.loads(original, object_pairs_hook=_unique_keys)
        config = load_config(path)
        if path.read_bytes() != original or config.get("auto_onboard") is not True:
            raise ValueError("auto onboarding disabled or configuration changed")
        hook = Path(config.get("automation_hook", "~/.local/bin/orca-bot-manual-hook")).expanduser()
        if not hook.is_file() or not os.access(hook, os.X_OK):
            raise ValueError("missing hook")
        call = local_cli(config)
        known, homes, jobs = inventory(call, Path(config["root"]))
        report = dict(registered=[], archived=[], pinned=[], automations=[], issues=[], applied=apply)
        allowed, docs = registry(config, known, homes, jobs, report)
        affected = [
            b for b in allowed.values() if any(Path(config["root"]) / b["path"] in p.parents for p in docs)
        ]
        if create is not None and options["--bot"] not in {b["name"] for b in allowed.values()}:
            raise ValueError("unknown creator")
        changes = [(p, None, content) for p, content in docs.items()]
        if config.get("onboard_index"):
            idx = index_update(config)
            if idx[1] != idx[2]:
                changes.append(idx)
        edits = []
        for row in jobs:
            ident = row["bot"]["botId"]
            if ident not in allowed:
                report["issues"].append(dict(code="unresolved-automation-owner", automation=row["id"]))
                continue
            bot = allowed[ident]
            try:
                proposed = plan_job(config, bot["name"], row, option)
                if was_advisory(config, row) and row["id"] not in config.get("advisory_ids", []):
                    config.setdefault("advisory_ids", []).append(row["id"])
                if proposed:
                    edits.append((row, proposed))
                    report["automations"].append(row["id"])
            except (ValueError, KeyError):
                report["issues"].append(dict(code="ambiguous-precheck", automation=row["id"]))
        for key in ("bots", "archived_bots", "advisory_ids"):
            if key in config:
                raw[key] = config[key]
        if raw != json.loads(original):
            changes.append((path, original, (json.dumps(raw, ensure_ascii=False, indent=2) + "\n").encode()))
        report["file_changes"] = len(changes)
        if not apply:
            return report
        if changes or edits:
            report["backup"] = persist_backup(path, changes, edits)
            commit_files(changes, path, config, affected)
        for row, proposed in edits:
            bot = allowed[row["bot"]["botId"]]
            try:
                if not proposed["command"].startswith("(") and not valid_bot(config, bot):
                    raise ValueError("document review required")
                apply_job(call, row, proposed)
            except (RuntimeError, ValueError, OSError):
                report["issues"].append(dict(code="precheck-unverified", automation=row["id"]))
        if create is not None:
            from guard_create import create_job

            report["created"] = create_job(config, option, create, call)
        return report


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("--config", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--create", nargs=argparse.REMAINDER, help="Orca automation create options with --bot")
    args = parser.parse_args()
    try:
        result = reconcile(args.config, apply=args.apply or args.create is not None, create=args.create)
    except Exception:
        print(
            "onboarding unavailable; verify configuration and Orca inventory before retrying", file=sys.stderr
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 3 if result["issues"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
