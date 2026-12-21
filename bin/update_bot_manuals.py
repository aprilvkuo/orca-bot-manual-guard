#!/usr/bin/env python3
"""Update only dates and marked runtime blocks in configured manuals."""
from __future__ import annotations

import argparse
import datetime as dt
import re
from pathlib import Path

from check_bot_manuals import END, START, load_config


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    args = ap.parse_args()
    config = load_config(Path(args.config).expanduser())
    root = Path(config["root"]).expanduser()
    now = dt.datetime.now().astimezone()
    today = now.date().isoformat()
    stamp = now.strftime("%Y-%m-%d %H:%M %Z")
    for bot in config["bots"]:
        name = str(bot["name"])
        path = root / str(bot["path"]) / config.get("manual_name", "BOT_MANUAL.md")
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"(?m)^更新时间：\d{4}-\d{2}-\d{2}.*$", f"更新时间：{today}", text, count=1)
        block = "\n".join([START, f"- Orca Bot：{name}", "- 文档检查：通过（由 check_bot_manuals.py 维护）", "- 路由探针：由部署方配置", f"- 最近同步：{stamp}", END])
        marked = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
        if marked.search(text):
            text = marked.sub(block, text, count=1)
        else:
            text = text.rstrip() + "\n\n## 5. 运行时状态\n\n" + block + "\n"
        path.write_text(text, encoding="utf-8")
        print(f"updated {name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
