"""Plan missing Bot documentation without mutating the Bot directory."""

from datetime import date
from pathlib import Path
import shlex
import stat
from urllib.parse import quote

from check_bot_manuals import END, START, _string
from check_bot_memory import _files

TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "BOT_MANUAL.md"
TOPICS = {
    "README.md": """# 文档导航

- [职责与范围](00-overview.md) 记录可承接的任务和需要确认的权限。
- [模型路由](10-routing.md) 记录已核实的执行配置和验证时间。
- [资料来源](90-sources.md) 说明如何核对运行记录和长期事实。
""",
    "00-overview.md": """# 职责与范围

请先核对 Bot 的身份说明和当前 Item 的目标。执行前明确交付物、验收标准和授权范围。

## 待复核

- 负责哪些任务，哪些请求需要转交？
- 可以读取和修改哪些资源？哪些操作需要另行确认？
""",
    "10-routing.md": """# 模型路由

模型、回退策略和适用范围待复核。手册中的 Agent 字段只记录 Orca 清单所示的执行端。
请逐项核对 Bot 设置和任务覆盖项，记录验证日期、检查方法与实测结果。
""",
    "90-sources.md": """# 资料来源

- 在 Orca 清单中核对 Bot 名称、Agent 和暂停状态。
- 在原 Item 中核对任务目标、产物版本和验收记录。
- 沿长期记忆的日期和主题索引查找依据。复用历史结论前，确认适用条件仍然成立。
""",
}


def _branches(node: dict, prefix: str = ""):
    for i, name in enumerate(sorted(node, key=lambda s: (s != "README.md", s)), 1):
        last = i == len(node)
        yield prefix + ("└── " if last else "├── ") + name + ("/" if node[name] else "")
        if node[name]:
            yield from _branches(node[name], prefix + ("    " if last else "│   "))


def _tree(files: set[Path]) -> str:
    tree = {}
    for path in files:
        node = tree
        for part in path.parts:
            if not _string(part) or START in part or END in part:
                raise ValueError("invalid document tree entry")
            node = node.setdefault(part, {})
    return "\n".join(_branches(tree))


def _manual(config: dict, row: dict, base: Path, files: set[Path]) -> bytes:
    source = config.get("onboard_template", str(TEMPLATE))
    if not _string(source):
        raise ValueError("invalid manual template")
    path = Path(source).expanduser()
    if not path.is_absolute() or _missing(path):
        raise ValueError("expected absolute path to manual template")
    text = path.read_text(encoding="utf-8")
    before, _, rest = text.partition(START)
    _, end, after = rest.partition(END)
    top, opening, tree = before.partition("```text\ndocs/\n")
    _, closing, bottom = tree.partition("\n```")
    if (
        not top.startswith("# <Bot 名称> Bot 手册")
        or "更新时间：YYYY-MM-DD" not in top
        or not closing
        or not end
        or text.count(START) != 1
        or text.count(END) != 1
        or not set(config.get("required_sections", [])).issubset(text.splitlines())
    ):
        raise ValueError("incompatible manual template")
    top = top.replace("更新时间：YYYY-MM-DD", f"更新时间：{date.today()}")
    top = top.replace("<Bot 名称>", row["name"], 1)
    for name in ("SOUL.md", "MEMORY.md", "bot.json"):
        if _missing(base / name):
            bottom = bottom.replace(f"`{name}`", f"{name}（待补齐）")
    before = top + opening + _tree(files) + closing + bottom
    before = before.replace(
        "<!-- 说明先读哪个文件，以及这个 Bot 的文档树如何分流。 -->",
        "先读 [文档导航](docs/README.md)，再按问题查阅主题文件。自动生成的内容待复核。",
    )
    paused = row.get("paused")
    status = "unknown" if paused is None else "paused" if paused else "active"
    block = f"""{START}
- Orca Bot：{status}, agent={row["agent"]}
- 文档结构检查：待复核
- 路由探针：未执行
- 最近同步：未同步
{END}"""
    after = after.replace("--bot '<Bot 名称>'", shlex.quote("--bot=" + row["name"]))
    return (before + block + after).encode("utf-8")


def _manual_path(config: dict, bot: dict) -> Path:
    root, path = config.get("root"), bot.get("path")
    if not _string(root) or not Path(root).is_absolute() or not _string(path):
        raise ValueError("invalid bot location")
    base, relative = Path(root), Path(path)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts or base.is_symlink():
        raise ValueError("unsafe bot location")
    for part in relative.parts:
        base /= part
        if base.is_symlink() or not base.is_dir():
            raise ValueError("missing or linked bot directory")

    name = config.get("manual_name", "BOT_MANUAL.md")
    if (
        not _string(name)
        or Path(name).name != name
        or name.startswith(".")
        or Path(name).suffix.lower() != ".md"
        or name.casefold() in {"soul.md", "memory.md", "agents.md", "claude.md", "model_routing.md"}
    ):
        raise ValueError("unsafe manual name")
    return base / name


def _missing(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return True
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("expected an unlinked regular file")
    return False


def plan_documents(config: dict, bot: dict, row: dict) -> dict[Path, bytes]:
    """Return absolute paths for exclusive creation. Never modify a Bot or run commands."""
    for field in ("name", "agent"):
        value = row.get(field)
        if not _string(value) or value.strip() != value or any(s in value for s in ("`", "<", ">", "](")):
            raise ValueError("invalid manual identity")
    if bot.get("name") != row["name"] or (row.get("paused") is not None and type(row["paused"]) is not bool):
        raise ValueError("invalid bot snapshot")
    manual = _manual_path(config, bot)
    docs = manual.parent / "docs"
    if docs.is_symlink() or (docs.exists() and not docs.is_dir()):
        raise ValueError("invalid docs directory")
    if not _missing(manual):
        index = docs / "README.md"
        link = quote(manual.name)
        intro = f"# 文档导航\n\n请按 [Bot 手册](../{link}) 的文档树查阅主题。新增主题时请同步更新两处索引。\n"
        return {index: intro.encode("utf-8")} if _missing(index) else {}
    existing = {p.relative_to(docs) for p in _files(docs)} if docs.exists() else set()
    plan = {docs / name: content.encode("utf-8") for name, content in TOPICS.items() if _missing(docs / name)}
    plan[manual] = _manual(config, row, manual.parent, existing | {p.relative_to(docs) for p in plan})
    return plan
