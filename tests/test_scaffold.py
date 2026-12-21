import json
import re
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))

from check_bot_manuals import check_docs, check_runtime
from check_bot_memory import check_bot
from guard_scaffold import plan_documents
from update_bot_manuals import synchronize

ROOT = Path(__file__).resolve().parents[1]


class ScaffoldTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.base = self.root / "demo"
        self.base.mkdir()
        self.bot = {"name": "Demo 助手", "path": "demo"}
        self.row = {"id": "demo-1", "name": self.bot["name"], "agent": "example", "paused": False}
        self.config = {"root": str(self.root), "bots": [self.bot]}
        (self.base / "bot.json").write_text(json.dumps(self.row))
        (self.base / "SOUL.md").write_text("# Example\n")
        (self.base / "MEMORY.md").write_text("# Memory\n")

    def plan(self):
        return plan_documents(self.config, self.bot, self.row)

    def install(self, plan):
        for dest, content in plan.items():
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as f:
                f.write(content)

    def test_new_bot_passes_checks_without_claiming_a_sync(self):
        before = {p: p.read_bytes() for p in self.base.iterdir()}
        plan = self.plan()
        self.assertEqual(before, {p: p.read_bytes() for p in self.base.iterdir()})
        self.assertEqual(
            {str(path.relative_to(self.base)) for path in plan},
            {
                "BOT_MANUAL.md",
                "docs/README.md",
                "docs/00-overview.md",
                "docs/10-routing.md",
                "docs/90-sources.md",
            },
        )
        self.install(plan)
        self.assertEqual(check_docs(self.config, None), [])
        self.assertEqual(check_runtime(self.config, None), [])
        self.assertEqual(check_bot(self.bot["name"], self.base), [])
        args = Namespace(bot=None, strict=True, check=True)
        self.assertTrue(synchronize(self.config, args))
        self.assertEqual(self.plan(), {})

    def test_existing_topics_and_nested_docs_survive_and_belong_to_the_tree(self):
        docs = self.base / "docs"
        existing = ["10-routing.md", "notes/a/b.md", "notes/a/c.txt", "notes/d.md", "archive/old.md"]
        for relative in existing:
            path = docs / relative
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("Existing source")
        plan = self.plan()
        self.assertTrue(set(plan).isdisjoint(docs / name for name in existing))
        self.install(plan)
        self.assertEqual(check_bot(self.bot["name"], self.base), [])
        self.assertEqual((docs / "10-routing.md").read_text(), "Existing source")

    def test_missing_index_only_does_not_expand_an_existing_manual(self):
        manual = self.base / "GUIDE.md"
        self.config["manual_name"] = manual.name
        manual.write_text("# Demo\n\n```text\ndocs/\n└── README.md\n```\n")
        plan = self.plan()
        self.assertEqual(set(plan), {self.base / "docs/README.md"})
        self.install(plan)
        self.assertEqual(check_bot(self.bot["name"], self.base, manual_name=manual.name), [])
        self.assertEqual(self.plan(), {})

    def test_display_name_remains_one_literal_hook_argument(self):
        name = "-Joe's $(touch oops) 'helper"
        self.bot["name"] = self.row["name"] = name
        manual = self.plan()[self.base / "BOT_MANUAL.md"].decode()
        command = re.search(r"`(orca-bot-manual-hook [^`]+)`", manual)[1]
        argv = subprocess.check_output(
            ["/bin/sh", "-c", "set -- " + command + '; printf "%s\\n" "$@"'],
            cwd=self.root,
            text=True,
        )
        self.assertFalse((self.root / "oops").exists())
        self.assertIn("--bot=" + name, argv.splitlines())

    def test_invalid_inventory_data_cannot_inject_markdown_or_change_identity(self):
        for changes in (
            {"name": "mismatched"},
            {"agent": "bad\n- injected"},
            {"agent": "<!-- bot-manual:runtime:end -->"},
            {"agent": ""},
            {"paused": "false"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                plan_documents(self.config, self.bot, dict(self.row, **changes))
        for name in ("\n#", "bad`name", "[x](url)", "<!-- bot-manual:runtime:end -->"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                plan_documents(self.config, dict(self.bot, name=name), dict(self.row, name=name))

    def test_bot_home_must_be_an_existing_relative_directory_inside_root(self):
        for path in (str(self.base), "..", ".", "", "missing", "demo/../demo", "demo/SOUL.md"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                plan_documents(self.config, dict(self.bot, path=path), self.row)

    def test_manual_cannot_target_platform_files_or_other_directories(self):
        for name in (
            "SOUL.md",
            "memory.md",
            "AGENTS.md",
            "CLAUDE.md",
            "bot.json",
            "memory/index.md",
            "docs/README.md",
            ".hidden.md",
            "../x.md",
            str(self.root / "x.md"),
            "",
            None,
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                plan_documents(dict(self.config, manual_name=name), self.bot, self.row)

    def test_refuses_links_even_when_dangling_or_pointing_back_inside(self):
        (self.root / "alias").symlink_to(self.base)
        with self.assertRaises(ValueError):
            plan_documents(self.config, dict(self.bot, path="alias"), self.row)
        for rel in ("docs", "BOT_MANUAL.md", "docs/README.md", "docs/10-routing.md", "docs/notes/example.md"):
            with self.subTest(rel=rel):
                link = self.base / rel
                link.parent.mkdir(exist_ok=True, parents=True)
                link.symlink_to(self.root / "absent")
                try:
                    with self.assertRaises(ValueError):
                        self.plan()
                finally:
                    link.unlink()

    def test_refuses_directory_in_place_of_a_file(self):
        (self.base / "docs/README.md").mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.plan()

    def test_deployed_template_and_custom_manual_name(self):
        template = self.root / "template.md"
        heading = "## 7. 补充"
        source = (ROOT / "templates/BOT_MANUAL.md").read_text()
        template.write_text(source + "\n" + heading + "\n")
        self.config.update(onboard_template=str(template), manual_name="指南.md", required_sections=[heading])
        self.row["paused"] = True
        (self.base / "bot.json").write_text(json.dumps(self.row))
        self.install(self.plan())
        self.assertEqual(check_docs(self.config, None), [])
        self.assertEqual(check_bot(self.bot["name"], self.base, manual_name="指南.md"), [])
        self.assertEqual(check_runtime(self.config, None), [])

    def test_rejects_malformed_or_linked_template(self):
        source = ROOT / "templates/BOT_MANUAL.md"
        alias = self.root / "alias.md"
        alias.symlink_to(source)
        template = self.root / "template.md"
        template.write_text(source.read_text().replace("```text", "oops"))
        for path in (template, alias, self.root / "missing.md"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                plan_documents(dict(self.config, onboard_template=str(path)), self.bot, self.row)

    def test_missing_platform_files_are_not_created_or_linked(self):
        (self.base / "SOUL.md").unlink()
        (self.base / "bot.json").unlink()
        self.install(self.plan())
        self.assertEqual(check_bot(self.bot["name"], self.base), [])
        self.assertFalse((self.base / "SOUL.md").exists())
        self.assertFalse((self.base / "bot.json").exists())

    def test_file_names_cannot_end_the_tree_or_inject_manual_sections(self):
        docs = self.base / "docs"
        docs.mkdir()
        bad = docs / "injected\n```\n## New section"
        bad.touch()
        with self.assertRaises(ValueError):
            self.plan()
