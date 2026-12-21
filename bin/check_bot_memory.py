#!/usr/bin/env python3
"""Read-only consistency checker for configured Orca Bot memory trees."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

DATE_RE = re.compile(r"^\s*-\s+(\d{4}-\d{2}-\d{2})\s+(.+?)\s*$")
BULLET_RE = re.compile(r"^\s*-\s+")
JOURNAL_RE = re.compile(r"^\s*-\s+\d{4}-\d{2}-\d{2}\s*\|\s*item\s*#\d+\s*\|", re.I)
TREE_RE = re.compile(r"^[├└]──\s+([^\s]+)")
CODE_TOKEN_RE = re.compile(r"`([^`]+)`")
LOCAL_RELATIVE_PREFIXES = ("docs/", "memory/", "scripts/", "skills/")
LOCAL_FILENAMES = {"BOT_MANUAL.md", "MODEL_ROUTING.md", "SOUL.md", "AGENTS.md", "bot.json"}


@dataclass(frozen=True)
class Issue:
    severity: str
    code: str
    bot: str
    path: str
    line: Optional[int]
    message: str

    def as_dict(self) -> dict:
        return asdict(self)


def _issue(severity: str, code: str, bot: str, path: Path, message: str, line: Optional[int] = None) -> Issue:
    return Issue(severity, code, bot, str(path), line, message)


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def _strip_punctuation(token: str) -> str:
    return token.strip().strip(".,;:，。；：、)]}>")


def _reference_target(token: str, bot_dir: Path) -> Optional[Path]:
    token = _strip_punctuation(token.strip())
    if not token or any(ch in token for ch in "*{}[]$\n"):
        return None
    if token.startswith(("http://", "https://", "git@", "ssh://")):
        return None
    if token.startswith("/"):
        return Path(token) if token.startswith(str(bot_dir.parent) + "/") else None
    if token in LOCAL_FILENAMES:
        return bot_dir / token
    if token.startswith(LOCAL_RELATIVE_PREFIXES):
        return bot_dir / token
    return None


def _iter_markdown_for_refs(bot_dir: Path, manual_name: str) -> list[Path]:
    paths = []
    for candidate in (bot_dir / "MEMORY.md", bot_dir / manual_name):
        if candidate.exists():
            paths.append(candidate)
    docs = bot_dir / "docs"
    if docs.exists():
        paths.extend(sorted(docs.rglob("*.md")))
    return paths


def _check_references(bot: str, bot_dir: Path, manual_name: str, issues: list[Issue]) -> None:
    seen = set()
    for path in _iter_markdown_for_refs(bot_dir, manual_name):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            issues.append(_issue("error", "unreadable-document", bot, path, str(exc)))
            continue
        for line_no, line in enumerate(lines, 1):
            for raw_token in CODE_TOKEN_RE.findall(line):
                target = _reference_target(raw_token, bot_dir)
                if target is None:
                    continue
                key = (path, str(target))
                if key in seen:
                    continue
                seen.add(key)
                if target.exists():
                    continue
                try:
                    relative = target.relative_to(bot_dir)
                except ValueError:
                    relative = None
                if relative is not None and any(
                    sibling.is_dir() and (sibling / relative).exists()
                    for sibling in bot_dir.parent.iterdir()
                    if sibling != bot_dir
                ):
                    continue
                issues.append(_issue(
                    "warning", "broken-local-reference", bot, path,
                    f"本地引用不存在：{raw_token}", line_no,
                ))


def _check_manual_tree(bot: str, bot_dir: Path, manual_name: str, issues: list[Issue]) -> None:
    manual = bot_dir / manual_name
    docs = bot_dir / "docs"
    if not manual.exists():
        issues.append(_issue("error", "missing-manual", bot, manual, f"缺少 {manual_name}"))
        return
    if not docs.is_dir():
        issues.append(_issue("error", "missing-docs-dir", bot, docs, "缺少 docs/ 目录"))
        return
    manual_text = manual.read_text(encoding="utf-8", errors="replace")
    listed = {match.group(1) for line in manual_text.splitlines() if (match := TREE_RE.match(line))}
    for filename in sorted(listed):
        target = docs / filename
        if not target.is_file():
            issues.append(_issue("warning", "manual-tree-missing-file", bot, manual, f"手册树列出但文件不存在：docs/{filename}"))
    actual = {str(path.relative_to(docs)) for path in docs.rglob("*") if path.is_file()}
    for filename in sorted(actual - listed):
        issues.append(_issue("warning", "manual-tree-orphan-file", bot, docs / filename, f"docs/ 文件未出现在手册树：{filename}"))
    if not (docs / "README.md").exists():
        issues.append(_issue("error", "missing-docs-readme", bot, docs / "README.md", "缺少 docs/README.md"))
    stamp = re.search(r"(?m)^更新时间：(\d{4}-\d{2}-\d{2})", manual_text)
    if stamp:
        try:
            manual_date = dt.date.fromisoformat(stamp.group(1))
            newest_doc_mtime = max((p.stat().st_mtime for p in docs.rglob("*") if p.is_file()), default=0)
            if newest_doc_mtime and dt.date.fromtimestamp(newest_doc_mtime) > manual_date:
                issues.append(_issue(
                    "warning", "manual-maybe-stale", bot, manual,
                    f"docs/ 最近修改日期晚于手册更新时间（{dt.date.fromtimestamp(newest_doc_mtime)} > {manual_date}）",
                ))
        except (ValueError, OSError):
            pass


def _check_journal_duplicates(bot: str, bot_dir: Path, issues: list[Issue]) -> None:
    memory_dir = bot_dir / "memory"
    if not memory_dir.is_dir():
        return
    for path in sorted(memory_dir.rglob("*.md")):
        entries = []
        for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if JOURNAL_RE.match(line):
                entries.append((line_no, _normalise(line)))
        counts = Counter(text for _, text in entries)
        for text, count in counts.items():
            if count > 1:
                first_line = next(line_no for line_no, value in entries if value == text)
                issues.append(_issue(
                    "warning", "duplicate-journal-entry", bot, path,
                    f"同一 Item 日志行在同一文件重复 {count} 次，可能导致重复工作记录：{text[:180]}", first_line,
                ))


def check_bot(bot: str, bot_dir: Path, *, now: Optional[dt.date] = None, stale_days: int = 90, manual_name: str = "BOT_MANUAL.md") -> list[Issue]:
    """Inspect one Bot home without modifying any file."""
    now = now or dt.date.today()
    issues: list[Issue] = []
    memory_path = bot_dir / "MEMORY.md"
    if not memory_path.exists():
        issues.append(_issue("error", "missing-memory", bot, memory_path, "缺少 MEMORY.md"))
    else:
        lines = memory_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if not lines or lines[0].strip() != "# Memory":
            issues.append(_issue("error", "invalid-memory-header", bot, memory_path, "MEMORY.md 第一行应为 '# Memory'", 1))
        facts = []
        for line_no, line in enumerate(lines, 1):
            if not BULLET_RE.match(line):
                continue
            match = DATE_RE.match(line)
            if not match:
                issues.append(_issue("error", "invalid-memory-fact", bot, memory_path, "长期事实应以 '- YYYY-MM-DD ' 开头", line_no))
                continue
            try:
                fact_date = dt.date.fromisoformat(match.group(1))
            except ValueError:
                issues.append(_issue("error", "invalid-memory-date", bot, memory_path, f"日期无效：{match.group(1)}", line_no))
                continue
            fact = _normalise(match.group(2))
            facts.append((line_no, fact_date, fact))
            if (now - fact_date).days > stale_days:
                issues.append(_issue("warning", "stale-memory-fact", bot, memory_path, f"长期事实已超过 {stale_days} 天未更新：{match.group(1)}", line_no))
        seen = {}
        previous_date = None
        for line_no, fact_date, fact in facts:
            if fact in seen:
                issues.append(_issue("warning", "duplicate-memory-fact", bot, memory_path, f"长期事实与第 {seen[fact]} 行重复", line_no))
            else:
                seen[fact] = line_no
            if previous_date is not None and fact_date > previous_date:
                issues.append(_issue("warning", "memory-order", bot, memory_path, "MEMORY.md 不是按日期从新到旧排列", line_no))
            previous_date = fact_date
    _check_manual_tree(bot, bot_dir, manual_name, issues)
    _check_references(bot, bot_dir, manual_name, issues)
    _check_journal_duplicates(bot, bot_dir, issues)
    return issues


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="只读检查 Orca Bot 记忆与文档树")
    parser.add_argument("--config")
    parser.add_argument("--root", type=Path, help="没有 config 时扫描该根目录下的 Bot 目录")
    parser.add_argument("--path", type=Path, help="只检查一个 Bot 目录")
    parser.add_argument("--bot")
    parser.add_argument("--stale-days", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true", help="发现 error 时返回非零；warning 不阻断")
    args = parser.parse_args(argv)
    try:
        config = {}
        if args.path:
            targets = [(args.bot or args.path.name, args.path.expanduser())]
            stale_days = args.stale_days if args.stale_days is not None else 90
            manual_name = "BOT_MANUAL.md"
            enabled = True
        elif args.config:
            from check_bot_manuals import load_config
            config = load_config(Path(args.config).expanduser())
            root = Path(config["root"]).expanduser()
            stale_days = args.stale_days if args.stale_days is not None else int(config.get("memory_stale_days", 90))
            manual_name = str(config.get("manual_name", "BOT_MANUAL.md"))
            targets = []
            for bot in config["bots"]:
                name = str(bot.get("name", ""))
                if args.bot and name != args.bot:
                    continue
                targets.append((name, root / str(bot.get("path", ""))))
            enabled = bool(config.get("memory_check", False))
        elif args.root:
            root = args.root.expanduser()
            targets = [
                (path.name, path)
                for path in sorted(root.iterdir())
                if path.is_dir() and ((path / "MEMORY.md").exists() or (path / "BOT_MANUAL.md").exists())
            ]
            if args.bot:
                targets = [(name, path) for name, path in targets if name == args.bot]
            stale_days = args.stale_days if args.stale_days is not None else 90
            manual_name = "BOT_MANUAL.md"
            enabled = True
        else:
            raise ValueError("provide --config, --root, or --path")
        findings = []
        if enabled:
            for name, path in targets:
                findings.extend(check_bot(name, path, stale_days=max(0, stale_days), manual_name=manual_name))
    except Exception as exc:
        findings = [Issue("error", "checker-failure", args.bot or "config", str(args.config), None, str(exc))]
        targets = []
    errors = [item for item in findings if item.severity == "error"]
    result = {
        "ok": not errors,
        "read_only": True,
        "bots": [name for name, _ in targets],
        "summary": {"errors": len(errors), "warnings": len(findings) - len(errors)},
        "findings": [item.as_dict() for item in findings],
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif findings:
        print(f"BOT_MEMORY check: {len(errors)} error(s), {len(findings) - len(errors)} warning(s)")
        for item in findings:
            location = f"{item.path}:{item.line}" if item.line else item.path
            print(f"- [{item.severity}] {item.bot} {item.code} {location} — {item.message}")
    else:
        print(f"BOT_MEMORY check passed ({len(targets)} Bot(s), read-only)")
    return 1 if args.strict and errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
