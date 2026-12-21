#!/usr/bin/env python3
"""Read-only consistency checker for configured Orca Bot memory trees."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

DATE_RE = re.compile(r"^-\s+(\d{4}-\d{2}-\d{2})\s+(\S.*?)\s*$")
BULLET_RE = re.compile(r"^-(?:\s|$)")
FENCE_RE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
JOURNAL_RE = re.compile(r"^-\s+\d{4}-\d{2}-\d{2}\s*\|\s*item\s*#\d+\s*\|", re.I)
TREE_RE = re.compile(r"^([│ \t]*)[├└]──\s+(\S+)")
REFERENCE_RE = re.compile(
    r"\x60([^\x60]+)\x60"  # inline code
    r"|\]\(\s*(?:<([^>]+)>|([^\s)]+))"  # Markdown destination
    r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*\)"""
)
LOCAL_RELATIVE_PREFIXES = ("docs/", "memory/", "scripts/", "skills/")
LOCAL_FILENAMES = {"BOT_MANUAL.md", "MEMORY.md", "MODEL_ROUTING.md", "SOUL.md", "AGENTS.md", "bot.json"}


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


def _prose(lines):
    """Yield source line numbers, ignoring fenced Markdown examples."""
    fence = ""
    for line_no, line in enumerate(lines, 1):
        marker = FENCE_RE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end() :].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        else:
            yield line_no, line


def _reference_targets(match, source: Path, bot_dir: Path) -> list[Path]:
    """Markdown links use their source file. Inline paths also support Bot conventions."""
    inline, bracketed, destination = match.groups()
    token = unquote(re.split(r"[?#]", (inline or bracketed or destination).strip(), maxsplit=1)[0])
    if not token or re.match(r"^(?:[a-zA-Z][\w+.-]*:|//|~|git@)", token):
        return []
    if any(ch in token for ch in "*{}[]$\x00"):
        return []
    conventional = token in LOCAL_FILENAMES or token.startswith(LOCAL_RELATIVE_PREFIXES)
    if inline and (
        any(ch.isspace() for ch in token)
        or not (conventional or token.startswith(("./", "../", "/")) or token.lower().endswith(".md"))
    ):
        return []
    candidates = [source.parent / token]
    if inline and conventional and source.parent != bot_dir:
        candidates.append(bot_dir / token)
    root = bot_dir.parent
    return [p for p in dict.fromkeys(c.resolve() for c in candidates) if p.is_relative_to(root)]


def _check_references(
    bot: str, bot_dir: Path, manual_name: str, issues: list[Issue], memory_links=None
) -> None:
    paths = [bot_dir / "MEMORY.md", bot_dir / manual_name]
    docs = bot_dir / "docs"
    if docs.is_dir():
        paths.extend(path for path in _files(docs) if path.suffix.lower() == ".md")
    for source in paths:
        if not source.is_file():
            continue
        seen = set()
        for line_no, line in _prose(source.read_text(encoding="utf-8").splitlines()):
            links = {}
            if memory_links and source == bot_dir / "MEMORY.md":
                digest = hashlib.sha256(line.strip().encode("utf-8")).hexdigest()
                links = memory_links.get(digest, {})
            for match in REFERENCE_RE.finditer(line):
                explicit = links.get(match[1]) if match[1] is not None else None
                if explicit is not None:
                    target = Path(explicit).expanduser()
                    if not target.is_absolute():
                        raise _ScanError("记忆引用目标应为绝对路径")
                    targets = [target]
                else:
                    targets = _reference_targets(match, source, bot_dir)
                key = (line_no if explicit is not None else None, tuple(targets))
                if not targets or key in seen:
                    continue
                seen.add(key)
                existing = sum(p.exists() for p in targets)
                if existing > 1:
                    issues.append(
                        _issue(
                            "warning",
                            "ambiguous-local-reference",
                            bot,
                            source,
                            "引用在当前目录和 Bot 根目录中同时存在，请写明相对路径",
                            line_no,
                        )
                    )
                elif not existing:
                    issues.append(
                        _issue(
                            "warning",
                            "broken-local-reference",
                            bot,
                            source,
                            "本地引用不存在，请核对相对路径",
                            line_no,
                        )
                    )


def _check_manual_tree(bot: str, bot_dir: Path, manual_name: str, issues: list[Issue]) -> None:
    manual = bot_dir / manual_name
    docs = bot_dir / "docs"
    if not manual.exists():
        issues.append(_issue("error", "missing-manual", bot, manual, f"缺少 {manual_name}"))
        return
    if not docs.is_dir():
        issues.append(_issue("error", "missing-docs-dir", bot, docs, "缺少 docs/ 目录"))
        return
    manual_text = manual.read_text(encoding="utf-8")
    actual = {p.relative_to(docs): p for p in _files(docs)}
    directories = {d for p in actual for d in p.parents}
    listed = set()
    stack = []
    for line_no, line in enumerate(manual_text.splitlines(), 1):
        match = TREE_RE.match(line.expandtabs())
        if not match:
            continue
        indent = len(match[1])
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1] if stack else Path()
        relative = parent / match[2]
        if relative == Path("docs") and not stack and match[2].endswith("/"):
            relative = Path()
        stack.append((indent, relative))
        if relative in directories:
            continue
        if relative not in actual:
            issues.append(
                _issue("warning", "manual-tree-missing-file", bot, manual, "手册树列出的路径不存在", line_no)
            )
        else:
            listed.add(relative)
    for filename in sorted(actual.keys() - listed):
        issues.append(_issue("warning", "manual-tree-orphan-file", bot, actual[filename], "文件未列入手册树"))
    if Path("README.md") not in actual:
        issues.append(_issue("error", "missing-docs-readme", bot, docs / "README.md", "缺少 docs/README.md"))
    stamp = re.search(r"(?m)^更新时间：(\d{4}-\d{2}-\d{2})", manual_text)
    if stamp and actual:
        try:
            manual_date = dt.date.fromisoformat(stamp[1])
        except ValueError:
            issues.append(_issue("error", "invalid-manual-date", bot, manual, "手册更新时间无效"))
            return
        newest = dt.date.fromtimestamp(max(p.stat().st_mtime for p in actual.values()))
        if newest > manual_date:
            issues.append(
                _issue("warning", "manual-maybe-stale", bot, manual, "docs/ 最近修改日期晚于手册更新时间")
            )


def _files(directory: Path):
    """Prune derived trees before traversing them, including historical snapshots."""
    for entry in sorted(directory.iterdir()):
        if entry.name.startswith(".") or entry.name.lower() in {"reports", "archive", "archives", "backups"}:
            continue
        if entry.is_symlink():
            raise _ScanError("拒绝扫描 symlink")
        if entry.is_dir():
            yield from _files(entry)
        elif entry.is_file():
            yield entry


def _check_journal_duplicates(bot: str, bot_dir: Path, issues: list[Issue]) -> None:
    memory_dir = bot_dir / "memory"
    if not memory_dir.is_dir():
        return
    for path in _files(memory_dir):
        if path.suffix.lower() != ".md":
            continue
        counts = Counter()
        first = {}
        for line_no, line in _prose(path.read_text(encoding="utf-8").splitlines()):
            if JOURNAL_RE.match(line):
                key = _normalise(line)
                counts[key] += 1
                first.setdefault(key, line_no)
        for key, count in counts.items():
            if count > 1:
                issues.append(
                    _issue(
                        "warning",
                        "duplicate-journal-entry",
                        bot,
                        path,
                        f"同一 Item 日志行在文件中出现 {count} 次，请复核记录",
                        first[key],
                    )
                )


def check_bot(
    bot: str,
    bot_dir: Path,
    *,
    now: Optional[dt.date] = None,
    stale_days: int = 90,
    manual_name: str = "BOT_MANUAL.md",
    memory_links: Optional[dict[str, dict[str, str]]] = None,
) -> list[Issue]:
    """Inspect one Bot home without modifying any file."""
    try:
        relative = Path(manual_name)
        if not relative.name or relative.is_absolute() or ".." in relative.parts:
            raise _ScanError("手册文件名无效")
        manual = bot_dir / relative
        if not manual.resolve().is_relative_to(bot_dir.resolve()):
            raise _ScanError("手册路径越界")
        for source in (bot_dir, manual, bot_dir / "MEMORY.md", bot_dir / "docs", bot_dir / "memory"):
            if source.is_symlink():
                raise _ScanError("拒绝扫描 symlink")
        return _inspect(bot, bot_dir.resolve(), now or dt.date.today(), stale_days, manual_name, memory_links)
    except (OSError, UnicodeError, RuntimeError, _ScanError) as exc:
        reason = str(exc) if isinstance(exc, _ScanError) else f"读取失败 ({type(exc).__name__})"
        return [_issue("error", "unreadable-document", bot, bot_dir, reason)]


def _inspect(
    bot: str, bot_dir: Path, now: dt.date, stale_days: int, manual_name: str, memory_links
) -> list[Issue]:
    issues: list[Issue] = []
    memory_path = bot_dir / "MEMORY.md"
    if not memory_path.is_file():
        issues.append(_issue("error", "missing-memory", bot, memory_path, "缺少 MEMORY.md"))
    else:
        lines = memory_path.read_text(encoding="utf-8").splitlines()
        if not lines or lines[0].strip() != "# Memory":
            issues.append(
                _issue(
                    "error", "invalid-memory-header", bot, memory_path, "MEMORY.md 第一行应为 '# Memory'", 1
                )
            )
        facts = []
        for line_no, line in _prose(lines):
            if not BULLET_RE.match(line):
                continue
            match = DATE_RE.match(line)
            if not match:
                issues.append(
                    _issue(
                        "error",
                        "invalid-memory-fact",
                        bot,
                        memory_path,
                        "长期事实应以 '- YYYY-MM-DD ' 开头",
                        line_no,
                    )
                )
                continue
            try:
                fact_date = dt.date.fromisoformat(match.group(1))
            except ValueError:
                issues.append(
                    _issue(
                        "error",
                        "invalid-memory-date",
                        bot,
                        memory_path,
                        f"日期无效：{match.group(1)}",
                        line_no,
                    )
                )
                continue
            if fact_date > now:
                issues.append(
                    _issue("error", "future-memory-date", bot, memory_path, "长期事实日期晚于今天", line_no)
                )
                continue
            fact = _normalise(match.group(2))
            facts.append((line_no, fact_date, fact))
            if (now - fact_date).days > stale_days:
                issues.append(
                    _issue(
                        "warning",
                        "stale-memory-fact",
                        bot,
                        memory_path,
                        f"事实记录已超过 {stale_days} 天，建议复核",
                        line_no,
                    )
                )
        seen = {}
        previous_date = None
        for line_no, fact_date, fact in facts:
            if fact in seen:
                issues.append(
                    _issue(
                        "warning",
                        "duplicate-memory-fact",
                        bot,
                        memory_path,
                        f"长期事实与第 {seen[fact]} 行重复",
                        line_no,
                    )
                )
            else:
                seen[fact] = line_no
            if previous_date is not None and fact_date > previous_date:
                issues.append(
                    _issue(
                        "warning",
                        "memory-order",
                        bot,
                        memory_path,
                        "MEMORY.md 不是按日期从新到旧排列",
                        line_no,
                    )
                )
            previous_date = fact_date
    _check_manual_tree(bot, bot_dir, manual_name, issues)
    _check_references(bot, bot_dir, manual_name, issues, memory_links)
    _check_journal_duplicates(bot, bot_dir, issues)
    return issues


class _ScanError(ValueError):
    """A diagnostic safe for CLI output."""


def _discovered(path: Path) -> dict:
    metadata = path / "bot.json"
    if path.is_symlink() or metadata.is_symlink():
        raise _ScanError("拒绝扫描 symlink")
    if not metadata.exists():
        return {"path": path.name, "name": path.name}
    info = json.loads(metadata.read_text(encoding="utf-8"))
    if not isinstance(info, dict) or "name" not in info:
        raise _ScanError("bot.json 缺少有效名称")
    return {**info, "path": path.name}


def _targets(args):
    if args.path:
        path = args.path.expanduser().absolute()
        root, config = path.parent, {"bots": [_discovered(path)]}
    elif args.root:
        root = args.root.expanduser()
        markers = ("bot.json", "MEMORY.md", "BOT_MANUAL.md")
        config = {
            "bots": [
                _discovered(p)
                for p in sorted(root.iterdir())
                if p.is_dir() and any((p / marker).exists() for marker in markers)
            ]
        }
    else:
        from check_bot_manuals import load_config

        config = load_config(Path(args.config).expanduser() if args.config else None)
        root = Path(config["root"]).expanduser()
    targets = []
    known = set()
    for bot in config["bots"]:
        path = root / bot["path"]
        aliases = bot.get("aliases", [])
        if not isinstance(aliases, list):
            raise _ScanError("Bot 别名应为列表")
        keys = [bot["name"], path.name, *aliases]
        if "id" in bot:
            keys.append(bot["id"])
        if not all(isinstance(k, str) and k.strip() for k in keys):
            raise _ScanError("Bot 名称或别名无效")
        if known.intersection(keys):
            raise _ScanError("Bot 名称或别名有歧义")
        known.update(keys)
        if args.bot is None or args.bot in keys:
            targets.append((bot["name"], path))
    if not targets:
        raise _ScanError("未找到匹配的 Bot")
    return config, targets


def _nonempty_path(value: str) -> Path:
    if not value.strip():
        raise argparse.ArgumentTypeError("路径不能为空")
    return Path(value)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="只读检查 Orca Bot 记忆与文档树", allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--config", type=_nonempty_path)
    mode.add_argument("--root", type=_nonempty_path, help="扫描根目录下的 Bot 目录")
    mode.add_argument("--path", type=_nonempty_path, help="只检查一个 Bot 目录")
    parser.add_argument("--bot")
    parser.add_argument("--stale-days", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true", help="兼容旧命令，错误始终返回非零，警告不阻断")
    args = parser.parse_args(argv)
    try:
        config, targets = _targets(args)
        if not (args.path or args.root) and not config.get("memory_check", False):
            raise _ScanError("配置未启用 memory_check")
        stale_days = args.stale_days if args.stale_days is not None else config.get("memory_stale_days", 90)
        if stale_days < 0:
            raise _ScanError("复核天数不能为负数")
        manual_name = config.get("manual_name", "BOT_MANUAL.md")
        trusted_links = {}
        if not (args.path or args.root):
            trusted_links = {b["name"]: b.get("memory_links") for b in config["bots"]}
        findings = []
        for name, path in targets:
            findings.extend(
                check_bot(
                    name,
                    path,
                    stale_days=stale_days,
                    manual_name=manual_name,
                    memory_links=trusted_links.get(name),
                )
            )
    except Exception as exc:
        reason = str(exc) if isinstance(exc, _ScanError) else f"检查器执行失败 ({type(exc).__name__})"
        findings = [
            Issue(
                "error",
                "checker-failure",
                args.bot or "config",
                str(args.config or args.path or args.root or ""),
                None,
                reason,
            )
        ]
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
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
