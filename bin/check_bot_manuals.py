#!/usr/bin/env python3
"""Validate configured Orca Bot manuals without third-party dependencies."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

START = "<!-- bot-manual:runtime:start -->"
END = "<!-- bot-manual:runtime:end -->"


def load_config(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("bots"), list):
        raise ValueError("config must contain a bots list")
    return data


def section(text: str, heading: str) -> str:
    match = re.search(rf"(?ms)^{re.escape(heading)}\s*$\n(.*?)(?=^##\s|\Z)", text)
    return match.group(1) if match else ""


def check_docs(config: dict, bot_filter: str | None) -> list[str]:
    root = Path(config["root"]).expanduser()
    manual_name = config.get("manual_name", "BOT_MANUAL.md")
    required = config.get("required_sections", ["## 1. 这份手册怎么用", "## 2. 文档树", "## 3. 快速检索", "## 4. 权威来源边界", "## 5. 运行时状态", "## 6. 维护与验证"])
    forbidden = config.get("forbidden_in_default_route", [])
    errors: list[str] = []
    for bot in config["bots"]:
        name = str(bot.get("name", ""))
        if bot_filter and name != bot_filter:
            continue
        path = root / str(bot.get("path", "")) / manual_name
        if not path.exists():
            errors.append(f"{name}: missing {path}")
            continue
        text = path.read_text(encoding="utf-8")
        if not text.startswith(f"# {name} Bot 手册"):
            errors.append(f"{name}: title mismatch")
        if not re.search(r"(?m)^更新时间：\d{4}-\d{2}-\d{2}$", text):
            errors.append(f"{name}: invalid 更新时间")
        for heading in required:
            if heading not in text:
                errors.append(f"{name}: missing {heading}")
        docs_index = root / str(bot.get("path", "")) / "docs" / "README.md"
        if not docs_index.exists():
            errors.append(f"{name}: missing docs/README.md")
        route_path = root / str(bot.get("path", "")) / "docs" / "10-routing.md"
        route = route_path.read_text(encoding="utf-8") if route_path.exists() else ""
        for term in forbidden:
            if term in route:
                errors.append(f"{name}: forbidden default-route term: {term}")
        if START not in text or END not in text:
            errors.append(f"{name}: missing runtime markers")
    return errors


def check_runtime(config: dict, bot_filter: str | None) -> list[str]:
    errors: list[str] = []
    for command in config.get("strict_commands", []):
        if not isinstance(command, list) or not command:
            errors.append("strict_commands contains an invalid command")
            continue
        try:
            proc = subprocess.run([str(part) for part in command], text=True, capture_output=True, timeout=30, check=False)
        except OSError as exc:
            errors.append(f"runtime command failed to start: {exc}")
            continue
        if proc.returncode:
            detail = (proc.stdout or proc.stderr).strip().splitlines()[-1:] or ["no output"]
            errors.append(f"runtime command exit={proc.returncode}: {detail[0]}")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--bot")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    try:
        config = load_config(Path(args.config).expanduser())
        errors = check_docs(config, args.bot)
        if args.strict:
            errors.extend(check_runtime(config, args.bot))
    except Exception as exc:
        errors = [str(exc)]
    result = {"ok": not errors, "errors": errors}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif errors:
        print("BOT_MANUAL check failed:\n" + "\n".join(f"- {e}" for e in errors))
    else:
        print(f"BOT_MANUAL check passed ({'strict' if args.strict else 'docs-only'})")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
