"""Create an Orca Bot automation with its guard already attached."""

from __future__ import annotations

import json
import re
from pathlib import Path

from check_bot_manuals import _unique_keys, selected_bots


SWITCHES = {"--once", "--enabled", "--disabled"}
VALUES = {
    "--bot",
    "--name",
    "--prompt",
    "--trigger",
    "--schedule",
    "--time",
    "--day",
    "--timezone",
    "--by",
    "--precheck",
    "--precheck-timeout",
    "--agent",
    "--model",
    "--effort",
    "--runs-in",
    "--results-to",
    "--item",
    "--missed-run-grace-minutes",
}


def _parse(argv):
    options = {}
    forwarded = []
    tokens = iter(argv)
    for flag in tokens:
        if flag in options or flag not in SWITCHES | VALUES:
            raise ValueError("unsupported or duplicate create option")
        value = None
        if flag in VALUES:
            value = next(tokens, None)
            if not value or not value.strip() or value.startswith("-") or "\0" in value:
                raise ValueError("invalid or missing value for " + flag)
        options[flag] = value
        if flag not in {"--precheck", "--precheck-timeout"}:
            forwarded.append(flag)
            if value is not None:
                forwarded.append(value)
    if not {"--name", "--bot", "--prompt"} <= options.keys():
        raise ValueError("create requires --bot, --name and --prompt")
    if {"--enabled", "--disabled"} <= options.keys():
        raise ValueError("conflicting enabled flags")
    if len(options.keys() & {"--trigger", "--schedule", "--once"}) != 1 or ("--once" in options) != (
        "--by" in options
    ):
        raise ValueError("specify one schedule or --once --by")
    seconds = options.get("--precheck-timeout", "60")
    if not seconds.isascii() or not seconds.isdecimal() or len(seconds) > 9 or int(seconds) < 1:
        raise ValueError("invalid precheck timeout")
    return options, forwarded, int(seconds)


def create_job(config: dict, config_file: Path | None, argv: list[str], call) -> dict:
    from guard_jobs import plan_job

    options, forwarded, timeout = _parse(argv)
    name = options["--bot"]
    (bot,) = selected_bots(config, name)
    identity = Path(config["root"]) / bot["path"] / "bot.json"
    local = json.loads(identity.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    owner = local.get("id") if isinstance(local, dict) else None
    if not isinstance(owner, str) or not owner.strip() or local.get("name") != name:
        raise ValueError("invalid local bot identity")
    original = None
    if "--precheck" in options:
        original = {"command": options["--precheck"], "timeoutSeconds": timeout}
    row = {
        "id": "",
        "name": options["--name"],
        "bot": {"botId": owner},
        "enabled": "--disabled" not in options,
        "precheck": original,
    }
    check = plan_job(config, name, row, config_file) or original
    expected = {"command": check["command"], "timeoutSeconds": timeout}
    # A missing reply does not mean create failed. Never retry or remove an unverified job.
    try:
        result = call(
            "automations",
            "create",
            *forwarded,
            "--precheck",
            expected["command"],
            "--precheck-timeout",
            str(timeout),
        )
        job_id = result.get("automation", result)["id"]
        if (
            not isinstance(job_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]*", job_id)
            or result.get("id", job_id) != job_id
        ):
            raise ValueError
        saved = call("automations", "show", "--id", job_id)["automation"]
        if (
            saved["id"] == job_id
            and saved["bot"]["botId"] == owner
            and saved["name"] == row["name"]
            and saved.get("executionTargetType", "local") == "local"
            and saved["enabled"] is row["enabled"]
            and saved["precheck"] == expected
            and type(saved["precheck"]["timeoutSeconds"]) is int
        ):
            return {"id": job_id}
    except Exception:
        # CLI failures may contain the entire prompt or business command.
        pass
    raise ValueError("could not verify creation, inspect Orca before retrying")
