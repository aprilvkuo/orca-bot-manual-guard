#!/usr/bin/env python3
"""Read-only advisory task lookup. Never return task or memory text."""

import argparse
import datetime as dt
import json
import re
import time
from pathlib import Path

DONE = re.compile(
    r"^-\s+(\d{4}-\d\d-\d\d)\s*\|\s*(?:原 [^|]+ )?item\s*#(\d{1,15})"
    r"\s*(?:\([^|]*\))?\s*\|\s*done\s*\|\s*(.+)$",
    re.I,
)
FACT = re.compile(r"^-\s+(\d{4}-\d\d-\d\d)\s+(.+)$")


def _entries(bot, facts=False):
    if not bot.is_dir():
        raise ValueError("missing bot directory")
    directory = bot / "memory/journal"
    paths = []
    if not directory.parent.is_symlink() and not directory.is_symlink():
        paths = sorted(directory.glob("*.md"), reverse=True)[:24]
    if facts:
        paths.append(bot / "MEMORY.md")
    for path in paths:
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            lines = stream.read(512 * 1024).decode("utf-8", "replace").splitlines()
        fence = ""
        fact = path == bot / "MEMORY.md"
        for line, text in enumerate(lines, 1):
            text = text.strip()[:4096]
            if fence:
                if text.startswith(fence):
                    fence = ""
                continue
            if text.startswith(("~~~", "```")):
                fence = text[:3]
                continue
            match = (FACT if fact else DONE).match(text)
            if not match:
                continue
            day, *items, body = match.groups()
            try:
                dt.date.fromisoformat(day)
            except ValueError:
                continue
            item = int(items[0]) if items else None
            yield dict(item=item, date=day, line=line, path=str(path.relative_to(bot))), body


def _terms(text):
    text = re.sub(r"\bpr\s*#?\s*(\d+)", r"pr\1", text.casefold())
    words = set(re.findall(r"[a-z0-9]+(?:\.\d+)*", text))
    words.difference_update(("pr", "done", "the", "for", "and", "to", "a"))
    pairs = {
        chunk[i : i + 2] for chunk in re.findall(r"[\u3400-\u9fff]+", text) for i in range(len(chunk) - 1)
    }
    pairs.difference_update(("完成", "任务", "检查", "执行", "更新", "处理"))
    return words, pairs


def find_matches(bot_dir: Path, query: str, limit=3) -> list[dict]:
    """Require literal identifiers (including versions) and 60% Chinese bigram recall."""
    if not bot_dir.is_dir():
        raise ValueError("missing bot directory")
    words, pairs = _terms(query[:1024])
    if not pairs and not any(re.search("[a-z]{2}", w) for w in words):
        return []
    hits = {}
    for record, body in _entries(bot_dir, facts=True):
        ids, grams = _terms(body)
        common = len(pairs & grams)
        if not words <= ids or common < len(pairs) * 0.6:
            continue
        score = round(100 * (len(words) + common) / (len(words) + len(pairs)))
        key = record["item"] if record["item"] is not None else body.casefold()
        if key not in hits or (score, record["date"]) > (hits[key]["score"], hits[key]["date"]):
            hits[key] = dict(record, score=score)
    return sorted(hits.values(), key=lambda r: (r["score"], r["date"]), reverse=True)[
        : max(0, min(limit, 20))
    ]


CHANGE = re.compile(
    r"修改|切换|改为|变更|调整|更新|更换|新增|迁移|启用|停用|下线|\b(?:changed|updated|switched|migrated)\b",
    re.I,
)
SUBJECT = re.compile(
    r"默认|配置|路由|入口|脚本|bot\.json|\.py\b|\.sh\b|\b(?:default|config|routing|entrypoint)\b", re.I
)
READ_ONLY = re.compile(
    r"检查|核对|评审|审查|审计|是否|建议|计划|未改|未修改|不改|只读|review|check|read.only", re.I
)
ROUTING = re.compile(r"模型|路由|默认|agent|model|routing|default", re.I)


def _files(bot, patterns):
    for pattern in patterns:
        paths = [bot]
        for segment in pattern.split("/"):
            paths = [
                p for d in paths if d.is_dir() for p in sorted(d.glob(segment))[:128] if not p.is_symlink()
            ][:128]
        yield from (p for p in paths if p.is_file())


def postcheck(bot_dir: Path, since: float) -> list[dict]:
    """Journal dates have local-day precision. A relevant touch is only a review signal."""
    first_day = dt.date.fromtimestamp(since).isoformat()
    cutoff = dt.datetime.fromisoformat(first_day).timestamp()
    docs, reviewed = [], {}
    routing_stamp = float("-inf")
    for path in _files(
        bot_dir,
        ["MODEL_ROUTING.md", "BOT_MANUAL.md", "MEMORY.md", "docs/*.md", "memory/*.md", "skills/*/SKILL.md"],
    ):
        stamp = path.stat().st_mtime
        if stamp < cutoff:
            continue
        with path.open("rb") as stream:
            text = stream.read(65536).decode("utf-8", "replace")
        docs.append((path, stamp, text))
        if ROUTING.search(path.name):
            routing_stamp = max(stamp, routing_stamp)
        for item in re.findall(r"(?:item|任务)\s*#(\d{1,15})(?!\d)", text, re.I):
            reviewed[int(item)] = max(stamp, reviewed.get(int(item), stamp))

    findings = {}
    for rec, body in _entries(bot_dir):
        if rec["date"] < first_day:
            continue
        if not CHANGE.search(body) or not SUBJECT.search(body) or READ_ONLY.search(body):
            continue
        start = dt.datetime.fromisoformat(rec["date"]).timestamp()
        if reviewed.get(rec["item"], -1) >= start or (ROUTING.search(body) and routing_stamp >= start):
            continue
        findings.setdefault(
            rec["item"], dict(code="review-task-docs", path=rec["path"], line=rec["line"], item=rec["item"])
        )
    for path in _files(bot_dir, ["bot.json", "config.json", "scripts/*", "bin/*", "skills/*/scripts/*"]):
        if path.suffix not in ("", ".json", ".py", ".sh", ".js", ".ts", ".mjs", ".bash"):
            continue
        stamp = path.stat().st_mtime
        if stamp < since:
            continue
        if not any(
            updated >= stamp
            and (
                path.name in text
                or (path.name == "bot.json" and ROUTING.search(doc.name))
                or (doc.name == "SKILL.md" and doc.parent == path.parent.parent)
            )
            for doc, updated, text in docs
        ):
            rel = str(path.relative_to(bot_dir))
            findings[rel] = {"code": "review-file-docs", "path": rel}
    return list(findings.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--path", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--task")
    mode.add_argument("--since-hours", type=float)
    args = parser.parse_args()
    try:
        bot = args.path.expanduser()
        if not bot.is_dir():
            parser.error("missing bot directory")
        if args.task is not None:
            payload = {"matches": find_matches(bot, args.task)}
        elif 0 < args.since_hours <= 87600:
            payload = {"findings": postcheck(bot, time.time() - args.since_hours * 3600)}
        else:
            parser.error("invalid time range")
    except (OSError, ValueError, RuntimeError):
        parser.error("could not read bot data")
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
