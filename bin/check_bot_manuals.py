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


def _string(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _strings(values) -> bool:
    return isinstance(values, list) and all(_string(value) for value in values)


def _argv(value) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and _string(value[0])
        and all(isinstance(arg, str) and "\0" not in arg for arg in value)
    )


def _inside(base: Path, relative: str) -> Path:
    if not _string(relative) or Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise ValueError("expected a relative path")
    target = (base / relative).resolve()
    if base not in target.parents:
        raise ValueError("path outside target directory")
    return target


def _unique_keys(pairs) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate JSON key")
    return data


def load_config(path: Path | None = None) -> dict:
    path = (path or Path("~/.config/orca-bot-manual-guard/config.json")).expanduser().resolve()
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    if not isinstance(data, dict) or not _string(data.get("root")):
        raise ValueError("missing root")
    root = (path.parent / Path(data["root"]).expanduser()).resolve()
    data["root"] = str(root)
    if not isinstance(data.get("bots"), list) or not data["bots"]:
        raise ValueError("expected nonempty bots list")
    stale = data.get("memory_stale_days", 90)
    if type(stale) is not int or stale < 0 or type(data.get("memory_check", False)) is not bool:
        raise ValueError("invalid memory settings")
    for key in ("required_sections", "forbidden_in_default_route", "advisory_ids"):
        if not _strings(data.get(key, [])):
            raise ValueError("invalid " + key)
    for key in ("automation_hook", "audit_state"):
        if key in data and (not _string(data[key]) or not Path(data[key]).expanduser().is_absolute()):
            raise ValueError("expected absolute " + key)
    if type(data.get("all_bots", False)) is not bool:
        raise ValueError("invalid all_bots")
    if type(data.get("auto_onboard", False)) is not bool:
        raise ValueError("invalid auto_onboard")
    if "advisory_pattern" in data:
        if not _string(data["advisory_pattern"]):
            raise ValueError("invalid advisory pattern")
        try:
            re.compile(data["advisory_pattern"])
        except re.error:
            raise ValueError("invalid advisory pattern") from None
    commands = data.get("strict_commands", [])
    if not isinstance(commands, list) or not all(_argv(command) for command in commands):
        raise ValueError("invalid strict_commands")
    if "orca_cli" in data and not _string(data["orca_cli"]):
        raise ValueError("invalid orca_cli")
    paths, names = set(), set()
    for bot in data["bots"]:
        if not isinstance(bot, dict) or not _string(bot.get("name")):
            raise ValueError("invalid bot name")
        base = _inside(root, bot.get("path"))
        name = bot["name"].strip().casefold()
        if name in names or base in paths or bot["name"].strip() != bot["name"]:
            raise ValueError("ambiguous bot")
        names.add(name)
        paths.add(base)
        _inside(base, data.get("manual_name", "BOT_MANUAL.md"))
        _inside(base, bot.get("route_file", "docs/10-routing.md"))
        _inside(base, "bot.json")
        if type(bot.get("important", False)) is not bool or not _strings(bot.get("required_patterns", [])):
            raise ValueError("invalid route settings")
        if not _strings(bot.get("forbidden_patterns", [])) or not _strings(bot.get("automation_agents", [])):
            raise ValueError("invalid route exclusions or agents")
        links = bot.get("memory_links", {})
        if not isinstance(links, dict):
            raise ValueError("invalid memory links")
        for digest, targets in links.items():
            if not re.fullmatch("[0-9a-f]{64}", digest) or not isinstance(targets, dict) or not targets:
                raise ValueError("invalid memory link scope")
            for token, target in targets.items():
                if not (_string(token) and _string(target) and Path(target).expanduser().is_absolute()):
                    raise ValueError("expected absolute memory link target")
        checks = bot.get("audit_checks", [])
        if not isinstance(checks, list):
            raise ValueError("invalid source checks")
        for check in checks:
            if not isinstance(check, dict) or not _string(check.get("pattern")):
                raise ValueError("invalid source assertion")
            _inside(base, check.get("path"))
        for pattern in (
            bot.get("required_patterns", [])
            + bot.get("forbidden_patterns", [])
            + [check["pattern"] for check in checks]
        ):
            try:
                re.compile(pattern)
            except re.error:
                raise ValueError("invalid route pattern") from None
        expected = bot.get("health_expect", {})
        if "health_command" in bot and not _argv(bot["health_command"]):
            raise ValueError("invalid health_command")
        if (
            not isinstance(expected, dict)
            or ("health_expect" in bot and "health_command" not in bot)
            or any(isinstance(v, (dict, list)) for v in expected.values())
            or expected.get("ok", True) is not True
        ):
            raise ValueError("invalid health_expect")
    return data


def selected_bots(config: dict, bot_filter: str | None = None) -> list[dict]:
    bots = [bot for bot in config["bots"] if bot_filter is None or bot["name"] == bot_filter]
    if not bots:
        raise ValueError("unknown bot")
    if any(not (Path(config["root"]) / bot["path"]).is_dir() for bot in bots):
        raise ValueError("missing bot directory")
    if config.get("auto_onboard"):
        for bot in bots:
            if "id" not in bot:
                continue
            home = Path(config["root"]) / bot["path"]
            meta = home / "bot.json"
            if home.is_symlink() or meta.is_symlink():
                raise ValueError("linked identity")
            local = json.loads(meta.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
            if (
                not isinstance(local, dict)
                or local.get("id") != bot["id"]
                or local.get("name") != bot["name"]
            ):
                raise ValueError("pinned bot mismatch")
    return bots


_PROHIBITION = re.compile(
    r"禁止|严禁|禁用|不得|不允许|不可|不准|勿用|不在默认链路|不(?:再)?(?:使用|走|作为|启用|回退|用)|"
    r"\b(?:never|no|not|disallowed|forbidden|prohibited|disabled|avoid)\b",
    re.I,
)


def _route_errors(base: Path, bot: dict, forbidden: list[str]) -> list[str]:
    route = base / bot.get("route_file", "docs/10-routing.md")
    patterns = bot.get("required_patterns", [])
    if not route.is_file():
        required = bot.get("important") or patterns or bot.get("forbidden_patterns") or "route_file" in bot
        return ["missing route file"] if required else []
    text = route.read_text(encoding="utf-8")
    errors = [
        f"missing route pattern {i}"
        for i, pattern in enumerate(patterns, 1)
        if not re.search(pattern, text, re.MULTILINE)
    ]
    errors.extend(
        f"forbidden route pattern {i}"
        for i, pattern in enumerate(bot.get("forbidden_patterns", []), 1)
        if re.search(pattern, text, re.MULTILINE)
    )
    if bot.get("important") and not text.strip():
        errors.append("empty route file")
    # Only a prohibition in the same clause can exempt a term.
    for number, line in enumerate(text.splitlines(), 1):
        for clause in re.split(r"[,，;；。！？!?\t]|[.]\s+|\bbut\b|但(?:是)?", line, flags=re.I):
            if not _PROHIBITION.search(clause) and any(
                word.casefold() in clause.casefold() for word in forbidden
            ):
                errors.append(f"forbidden default route at line {number}")
                break
    return errors


def check_docs(config: dict, bot_filter: str | None) -> list[str]:
    root = Path(config["root"])
    manual_name = config.get("manual_name", "BOT_MANUAL.md")
    required = config.get(
        "required_sections",
        [
            "## 1. 这份手册怎么用",
            "## 2. 文档树",
            "## 3. 快速检索",
            "## 4. 权威来源边界",
            "## 5. 运行时状态",
            "## 6. 维护与验证",
        ],
    )
    errors = []
    for bot in selected_bots(config, bot_filter):
        name = bot["name"]
        base = root / bot["path"]
        path = base / manual_name
        if not path.is_file():
            errors.append(f"{name}: missing manual")
            continue
        text = path.read_text(encoding="utf-8")
        if not text.startswith(f"# {name} Bot 手册"):
            errors.append(f"{name}: title mismatch")
        if not re.search(r"(?m)^更新时间：\d{4}-\d{2}-\d{2}$", text):
            errors.append(f"{name}: invalid 更新时间")
        for heading in required:
            if heading not in text.splitlines():
                errors.append(f"{name}: missing {heading}")
        if not (base / "docs" / "README.md").is_file():
            errors.append(f"{name}: missing docs/README.md")
        for issue in _route_errors(base, bot, config.get("forbidden_in_default_route", [])):
            errors.append(f"{name}: {issue}")
        if text.count(START) != 1 or text.count(END) != 1 or text.index(END) < text.index(START):
            errors.append(f"{name}: invalid runtime markers")
    return errors


def _command(command: list[str], label: str, timeout: int, *, payload=False):
    try:
        result = subprocess.run(
            command,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if payload else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return None, f"{label}: timeout"
    except OSError:
        return None, f"{label}: failed to start"
    if result.returncode:
        return None, f"{label}: exit={result.returncode}"
    if not payload:
        return None, None
    try:
        data = json.loads(result.stdout, object_pairs_hook=_unique_keys)
        if isinstance(data, dict):
            return data, None
    except ValueError:
        pass
    return None, f"{label}: invalid JSON"


def check_commands(config: dict, bots: list[dict]) -> list[str]:
    errors = []
    for index, command in enumerate(config.get("strict_commands", []), 1):
        _, error = _command(command, f"runtime command {index}", 30)
        if error:
            errors.append(error)
    for bot in bots:
        if "health_command" not in bot:
            continue
        label = f"{bot['name']}: alias probe"
        payload, error = _command(bot["health_command"], label, 65, payload=True)
        expected = {"ok": True, **bot.get("health_expect", {})}
        if error:
            errors.append(error)
        elif any(
            key not in payload or type(payload[key]) is not type(value) or payload[key] != value
            for key, value in expected.items()
        ):
            errors.append(f"{label} failed")
    return errors


def snapshots(config: dict, bots: list[dict], *, require_identity=False) -> tuple[dict, list[str]]:
    """Read each source once. Never include CLI payloads or raw exceptions in diagnostics."""
    rows = None
    if "orca_cli" in config:
        target = ["--environment", "local"] if config.get("auto_onboard") else []
        command = [str(Path(config["orca_cli"]).expanduser()), "bot", "list", *target, "--json"]
        payload, error = _command(command, "Orca bot list", 20, payload=True)
        if error:
            return {}, [error]
        result = payload.get("result")
        rows = result.get("bots") if isinstance(result, dict) else None
        if payload.get("ok", True) is not True or not isinstance(rows, list):
            return {}, ["invalid Orca bot list"]

    values, errors = {}, []
    for bot in bots:
        name = bot["name"]
        identity = Path(config["root"]) / bot["path"] / "bot.json"
        if rows is None and not require_identity and not identity.exists():
            continue  # Portable manual-only installations.
        try:
            local = json.loads(identity.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
        except (OSError, ValueError):
            errors.append(f"{name}: unreadable bot.json")
            continue
        if not isinstance(local, dict) or local.get("name") != name or not _string(local.get("agent")):
            errors.append(f"{name}: invalid bot.json identity")
            continue
        agent = local["agent"]
        paused = local.get("paused")
        if rows is not None:
            matches = [r for r in rows if isinstance(r, dict) and r.get("name") == name]
            if (
                len(matches) != 1
                or matches[0].get("agent") != agent
                or (local.get("id") and matches[0].get("id", local["id"]) != local["id"])
            ):
                errors.append(f"{name}: Orca name or agent mismatch")
                continue
            paused = matches[0].get("paused")
        if paused is not None and type(paused) is not bool:
            errors.append(f"{name}: invalid paused flag")
            continue
        status = "unknown" if paused is None else "paused" if paused else "active"
        values[name] = f"- Orca Bot：{status}, agent={agent}"
    return values, errors


def check_runtime(config: dict, bot_filter: str | None) -> list[str]:
    bots = selected_bots(config, bot_filter)
    values, errors = snapshots(config, bots)
    for bot in bots:
        name = bot["name"]
        if name not in values:
            continue
        path = Path(config["root"]) / bot["path"] / config.get("manual_name", "BOT_MANUAL.md")
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        block = text.partition(START)[2].partition(END)[0]
        states = [line for line in block.splitlines() if line.startswith("- Orca Bot：")]
        if states != [values[name]]:
            errors.append(f"{name}: runtime snapshot mismatch")
    return errors + check_commands(config, bots)


def main() -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--config", type=Path)
    ap.add_argument("--bot")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    try:
        config = load_config(args.config)
        errors = check_docs(config, args.bot)
        if args.strict:
            errors.extend(check_runtime(config, args.bot))
    except (ValueError, OSError):
        print("invalid configuration or unknown bot", file=sys.stderr)
        return 2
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
