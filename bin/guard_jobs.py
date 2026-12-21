"""Plan and verify precheck edits without executing any business command."""

from __future__ import annotations

from pathlib import Path
import re
import shlex

from guard_audit import prefix

_HOOK = "orca-bot-manual-hook"
_ADVISORY_END = " || printf '%s\\n' 'guard: advisory unavailable' >&2)"
# Consume only literal arguments. In particular, never split on an operator in a quoted task name.
_WORD = re.compile(r"""(?:[^\s'"\\`$;&()<>|*?\[\]#]|'[^']*'|"[^"\\`$]*")+""")
_EXIT = ": || exit $?\n"


def _validate(precheck):
    if not isinstance(precheck, dict) or set(precheck) != {"command", "timeoutSeconds"}:
        raise ValueError("invalid precheck")
    cmd, seconds = precheck["command"], precheck["timeoutSeconds"]
    if not isinstance(cmd, str) or not cmd.strip() or cmd.startswith("--") or "\x00" in cmd:
        raise ValueError("invalid precheck command")
    if type(seconds) is not int or seconds < 1:
        raise ValueError("invalid precheck timeout")


def _split(config, precheck):
    """Return (advisory, business command) for a known prefix or a bare command."""
    if precheck is None:
        return False, ""
    _validate(precheck)
    command = precheck["command"]
    hook = str(Path(config.get("automation_hook", "~/.local/bin/" + _HOOK)).expanduser())

    def contains_guard(text):
        return any(marker in text for marker in (_HOOK, hook, shlex.quote(hook)))

    if not contains_guard(command):
        return False, command

    advisory = command.startswith("(")
    offset = int(advisory)
    words = []
    while len(words) < 8:
        match = _WORD.match(command, offset)
        if not match:
            break
        words.append(shlex.split(match.group())[0])
        offset = match.end()
        if command.startswith((" && ", _ADVISORY_END), offset) or offset == len(command):
            break
        if command[offset] != " ":
            raise ValueError("ambiguous guard separator")
        offset += 1

    if not words or (words[0] != hook and Path(words[0]).name != _HOOK):
        raise ValueError("ambiguous guard location")
    words.pop(0)
    if advisory:
        if not words or words.pop() != "--advisory" or not command.startswith(_ADVISORY_END, offset):
            raise ValueError("invalid advisory guard")
        offset += len(_ADVISORY_END)
    # Accept generated --key=value and legacy --key value forms, but never
    # discard unknown switches, redirections, or extra shell commands.
    seen = set()
    while words:
        key, sep, value = words.pop(0).partition("=")
        if not sep and words:
            value = words.pop(0)
            if value.startswith("--"):
                raise ValueError("ambiguous guard option")
        if key not in {"--bot", "--task", "--config"} or key in seen or not value:
            raise ValueError("invalid guard arguments")
        seen.add(key)
    if "--bot" not in seen:
        raise ValueError("missing guard owner")
    if offset == len(command):
        return advisory, ""
    tail = command[offset + 4 :]
    if not command.startswith(" && ", offset) or not tail.strip() or contains_guard(tail):
        raise ValueError("ambiguous guard continuation")
    return advisory, tail


def was_advisory(config, row):
    return _split(config, row["precheck"])[0]


def plan_job(config, name: str, row: dict, config_file: Path | None = None) -> dict | None:
    if not isinstance(row.get("name"), str) or not isinstance(row.get("id"), str) or "precheck" not in row:
        raise ValueError("incomplete automation")
    current = row["precheck"]
    previous, tail = _split(config, current)
    advisory = previous or row["id"] in config.get("advisory_ids", [])
    guard = prefix(config, name, row["name"], advisory, config_file)
    if tail:
        # In "guard && a || b", b can still run if guard fails. Exit the
        # precheck shell first for compound commands, retaining the raw tail.
        if (
            not guard.startswith("(")
            and not tail.startswith(_EXIT)
            and re.search(r"[;\n|&]", tail.replace(" && ", " "))
        ):
            tail = _EXIT + tail
        guard += " && " + tail
    proposed = dict(command=guard, timeoutSeconds=current["timeoutSeconds"] if current else 60)
    return None if proposed == current else proposed


def _stable(row):
    return {k: v for k, v in row.items() if k not in {"updatedAt", "nextRunAt"}}


def apply_job(call, row, proposed):
    """Compare before writing, then use show as the authority even if edit timed out."""
    job = row.get("id")
    if not isinstance(job, str) or not job.strip() or job.startswith("-") or "precheck" not in row:
        raise ValueError("incomplete automation")
    original = row["precheck"]
    if original is not None:
        _validate(original)
    _validate(proposed)

    def show():
        for _ in range(2):
            try:
                live = call("automations", "show", "--id", job)["automation"]
                if isinstance(live, dict) and live.get("id") == job and "precheck" in live:
                    return live
            except Exception:
                # A CLI error can contain the full prompt and command.
                pass
        raise RuntimeError("automation readback unavailable")

    def edit(precheck):
        args = (
            ("",)
            if precheck is None
            else (precheck["command"], "--precheck-timeout", str(precheck["timeoutSeconds"]))
        )
        try:
            call("automations", "edit", "--id", job, "--precheck", *args)
        except Exception:
            # Never retry a write. A missing reply does not mean it failed.
            pass

    if show() != row:
        raise RuntimeError("automation changed before edit")
    if original == proposed:
        return
    edit(proposed)
    after = show()
    if _stable(after) == _stable(dict(row, precheck=proposed)):
        return
    if after["precheck"] != proposed or after.get("bot") != row.get("bot") or show() != after:
        raise RuntimeError("automation edit unverified; rollback unsafe")
    edit(original)
    restored = show()
    if _stable(restored) != _stable(dict(after, precheck=original)):
        raise RuntimeError("automation rollback unverified")
    raise RuntimeError("automation drifted; precheck restored")
