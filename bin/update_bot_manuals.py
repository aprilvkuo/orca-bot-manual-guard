#!/usr/bin/env python3
"""Explicitly synchronize only validated, machine-owned runtime blocks."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import stat
import sys
import tempfile
from pathlib import Path

from check_bot_manuals import END, START, check_commands, check_docs, load_config, selected_bots, snapshots


def atomic_write(path: Path, original: bytes, updated: bytes) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
    try:
        staged.write_bytes(updated)
        staged.chmod(mode)
        if path.is_symlink() or path.read_bytes() != original:
            raise ValueError("manual changed during sync")
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def synchronize(config: dict, args) -> list[str]:
    bots = selected_bots(config, args.bot)
    errors = check_docs(config, args.bot)
    if errors:
        return errors
    values, errors = snapshots(config, bots, require_identity=True)
    if args.strict:
        errors.extend(check_commands(config, bots))
    if errors:
        return errors

    stamp = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    changes = []
    for bot in bots:
        name = bot["name"]
        path = Path(config["root"]) / bot["path"] / config.get("manual_name", "BOT_MANUAL.md")
        if path.is_symlink():
            return [f"{name}: refusing symlink manual"]
        source = path.read_bytes()
        text = source.decode("utf-8")
        before, _, remainder = text.partition(START)
        current, _, after = remainder.partition(END)
        probe = "别名可见" if args.strict and "health_command" in bot else "未执行"
        lines = [values[name], "- 文档结构检查：通过", f"- 路由探针：{probe}"]
        if args.check:
            # A new timestamp alone is never drift. An earlier probe can be newer
            # than the most recent content review and is not run in docs-only mode.
            old = current.strip().splitlines()
            if old[:2] != lines[:2] or (args.strict and lines[2] not in old):
                errors.append(f"{name}: runtime snapshot mismatch")
            continue
        newline = "\r\n" if "\r\n" in current else "\n"
        block = newline.join([START, *lines, f"- 最近同步：{stamp}", END])
        changes.append((path, source, (before + block + after).encode("utf-8")))
    for path, original, updated in changes:
        atomic_write(path, original, updated)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--bot")
    parser.add_argument("--check", action="store_true", help="report drift without writing")
    parser.add_argument(
        "--strict", action="store_true", help="run configured runtime commands and alias probes"
    )
    args = parser.parse_args()
    try:
        errors = synchronize(load_config(args.config), args)
    except (OSError, ValueError, RuntimeError):
        print("sync failed: check configuration, target and access", file=sys.stderr)
        return 2
    for error in errors:
        print(error, file=sys.stderr)
    return 3 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
