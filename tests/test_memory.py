import datetime as dt
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]


class MemoryGuardTests(unittest.TestCase):
    def make_fixture(self, memory: str) -> tuple[tempfile.TemporaryDirectory, Path]:
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        bot = root / "example"
        (bot / "docs").mkdir(parents=True)
        (bot / "MEMORY.md").write_text(memory, encoding="utf-8")
        (bot / "BOT_MANUAL.md").write_text(
            f"# example Bot 手册\n\n更新时间：{dt.date.today()}\n\n"
            "## 1. 这份手册怎么用\n\nA\n\n"
            "## 2. 文档树\n\n```text\n├── README.md\n└── 10-routing.md\n```\n\n"
            "## 3. 快速检索\n\nA\n\n"
            "## 4. 权威来源边界\n\nA\n\n"
            "## 5. 运行时状态\n\n<!-- bot-manual:runtime:start -->\nA\n<!-- bot-manual:runtime:end -->\n\n"
            "## 6. 维护与验证\n\nA\n",
            encoding="utf-8",
        )
        (bot / "docs" / "README.md").write_text("# docs\n", encoding="utf-8")
        (bot / "docs" / "10-routing.md").write_text("# route\n", encoding="utf-8")
        config = root / "config.json"
        config.write_text(
            json.dumps(
                {
                    "root": str(root),
                    "memory_check": True,
                    "bots": [{"name": "example", "path": "example"}],
                }
            ),
            encoding="utf-8",
        )
        return tmp, config

    def run_check(self, config: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / "bin/check_bot_memory.py"), "--config", str(config), *args],
            capture_output=True,
            text=True,
        )

    def test_clean_memory_is_ok_and_read_only(self):
        tmp, config = self.make_fixture(f"# Memory\n\n- {dt.date.today()} 一条事实。\n")
        self.addCleanup(tmp.cleanup)
        before = (Path(config).parent / "example" / "MEMORY.md").read_bytes()
        result = self.run_check(config, "--strict", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["summary"], {"errors": 0, "warnings": 0})
        self.assertEqual(before, (Path(config).parent / "example" / "MEMORY.md").read_bytes())

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "bin/check_bot_memory.py"), *args, "--json"],
            capture_output=True,
            text=True,
        )

    def test_root_resolves_display_name_directory_and_alias(self):
        tmp, config = self.make_fixture("# Memory\n")
        self.addCleanup(tmp.cleanup)
        bot = config.parent / "example"
        (bot / "bot.json").write_text('{"name":"Display Name","aliases":["alias"]}')
        for flag, path in (("--root", config.parent), ("--path", bot)):
            for key in ("Display Name", "example", "alias"):
                with self.subTest(flag=flag, key=key):
                    result = self.cli(flag, path, "--bot", key)
                    self.assertEqual(result.returncode, 0, result.stdout)
                    self.assertEqual(json.loads(result.stdout)["bots"], ["Display Name"])

    def test_scans_reject_unmatched_empty_and_ambiguous_targets(self):
        tmp, config = self.make_fixture("# Memory\n")
        self.addCleanup(tmp.cleanup)
        root = config.parent
        (root / "empty").mkdir()
        for flags in (
            ("--root", root, "--bot", "unknown"),
            ("--path", root / "example", "--bot", ""),
            ("--root", root / "empty"),
            ("--config", config, "--bot", "unknown"),
        ):
            with self.subTest(flags=flags):
                result = self.cli(*flags)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(json.loads(result.stdout)["ok"])
        (root / "other").mkdir()
        (root / "other/bot.json").write_text('{"name":"example"}')
        self.assertNotEqual(self.cli("--root", root, "--bot", "example").returncode, 0)
        (root / "other/bot.json").write_text('{"name":""}')
        self.assertNotEqual(self.cli("--root", root).returncode, 0)

    def test_cli_rejects_conflicting_options_abbreviations_and_disabled_scan(self):
        tmp, config = self.make_fixture("# Memory\n")
        self.addCleanup(tmp.cleanup)
        for flags in (
            ("--co", config),
            ("--config", config, "--root", config.parent),
            ("--config", config, "--stale-days", "-1"),
        ):
            with self.subTest(flags=flags):
                self.assertNotEqual(self.cli(*flags).returncode, 0)
        settings = json.loads(config.read_text())
        settings["memory_check"] = False
        config.write_text(json.dumps(settings))
        result = self.cli("--config", config)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("memory_check", result.stdout)

    def test_only_top_level_facts_outside_markdown_examples_are_checked(self):
        tmp, config = self.make_fixture(
            "# Memory\n- 2020-01-01 item\n  - nested detail\n"
            "  ~~~text\n- example\n  ~~~\n````md\n```\n- example\n````\n"
            "- missing date\n- 2020-02-31 bad date\n- 9999-01-01 future\n- 2020-02-01   \n"
        )
        self.addCleanup(tmp.cleanup)
        result = self.cli("--config", config)
        self.assertNotEqual(result.returncode, 0)
        findings = json.loads(result.stdout)["findings"]
        self.assertEqual(
            [(x["line"], x["code"]) for x in findings if x["severity"] == "error"],
            [
                (11, "invalid-memory-fact"),
                (12, "invalid-memory-date"),
                (13, "future-memory-date"),
                (14, "invalid-memory-fact"),
            ],
        )
        stale = next(x for x in findings if x["code"] == "stale-memory-fact")
        self.assertEqual(stale["severity"], "warning")
        self.assertIn("复核", stale["message"])

    def test_journal_reports_counts_without_raw_text_and_skips_generated_files(self):
        tmp, config = self.make_fixture("# Memory\n")
        self.addCleanup(tmp.cleanup)
        memory = config.parent / "example/memory"
        entry = "- 2020-01-01 | Item #1 | sensitive-example\n"
        for folder in ("journal", "archive", "backups", "reports"):
            path = memory / folder
            path.mkdir(parents=True)
            (path / "log.md").write_text(entry * 2 + "```\n" + entry + "```\n")
        result = self.cli("--config", config)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("sensitive-example", result.stdout + result.stderr)
        duplicates = [
            x for x in json.loads(result.stdout)["findings"] if x["code"] == "duplicate-journal-entry"
        ]
        self.assertEqual(len(duplicates), 1)
        self.assertIn("2", duplicates[0]["message"])

    def test_manual_tree_tracks_nested_directories_and_reports_missing_leaves(self):
        tmp, config = self.make_fixture("# Memory\n")
        self.addCleanup(tmp.cleanup)
        bot = config.parent / "example"
        nested = bot / "docs/guides/deep"
        nested.mkdir(parents=True)
        (nested / "topic.md").write_text("topic\n")
        manual = bot / "BOT_MANUAL.md"
        manual.write_text(
            manual.read_text().replace(
                "└── 10-routing.md",
                "├── guides/\n│   └── deep\n│       ├── topic.md\n│       └── lost.md\n└── 10-routing.md",
            )
        )
        result = self.cli("--config", config)
        self.assertEqual(result.returncode, 0)
        warnings = [x for x in json.loads(result.stdout)["findings"] if x["code"].startswith("manual-tree-")]
        self.assertEqual([(x["code"], x["line"]) for x in warnings], [("manual-tree-missing-file", 16)])

    def test_references_resolve_relative_to_source_or_explicit_bot(self):
        tmp, config = self.make_fixture("# Memory\n- 2020-01-01 `memory/missing-here.md`\n")
        self.addCleanup(tmp.cleanup)
        root = config.parent
        (root / "other/memory").mkdir(parents=True)
        (root / "other/memory/missing-here.md").write_text("# Other")
        (root / "example/memory").mkdir()
        (root / "example/memory/good.md").write_text("# Good")
        (root / "example/docs/README.md").write_text(
            "See `../memory/lost.md` and [missing](another.md#section).\n"
            "See `../memory/good.md` and `memory/good.md`.\n"
            "See [cross](../../other/memory/missing-here.md) and [route](10-routing.md#anchor).\n"
            "Ignore [web](https://example.org/file.md), [anchor](#here) and `command file.md`.\n"
            "```md\n[template](ignore.md)\n```\n"
            "See `./private-path.md` and [sensitive](<private space.md>).\n"
        )
        result = self.cli("--config", config)
        self.assertEqual(result.returncode, 0)
        findings = json.loads(result.stdout)["findings"]
        broken = sorted(
            (Path(x["path"]).name, x["line"]) for x in findings if x["code"] == "broken-local-reference"
        )
        self.assertEqual(
            broken, [("MEMORY.md", 2), ("README.md", 1), ("README.md", 1), ("README.md", 8), ("README.md", 8)]
        )
        self.assertNotIn("private", "".join(x["message"] for x in findings))

    def test_ambiguous_inline_paths_are_advisory(self):
        tmp, config = self.make_fixture("# Memory\n")
        self.addCleanup(tmp.cleanup)
        bot = config.parent / "example"
        for path in (bot / "docs/memory", bot / "memory"):
            path.mkdir()
            (path / "topic.md").write_text("Topic")
        (bot / "docs/README.md").write_text("Read `memory/topic.md` or [local](memory/topic.md).\n")
        result = self.cli("--config", config)
        self.assertEqual(result.returncode, 0)
        refs = [x for x in json.loads(result.stdout)["findings"] if "reference" in x["code"]]
        self.assertEqual(
            [(x["severity"], x["code"]) for x in refs], [("warning", "ambiguous-local-reference")]
        )

    def test_does_not_follow_symlinks_outside_the_bot(self):
        tmp, config = self.make_fixture("# Memory\n")
        self.addCleanup(tmp.cleanup)
        bot = config.parent / "example"
        outside = config.parent / "outside.md"
        outside.write_text("# Memory\n")
        for name in ("docs/link.md", "bot.json", "MEMORY.md"):
            with self.subTest(name=name):
                link = bot / name
                if link.exists():
                    link.unlink()
                link.symlink_to(outside)
                result = self.cli("--root", config.parent)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("symlink", result.stdout)
                link.unlink()

    def test_paths_must_not_default_to_cwd_when_explicitly_empty(self):
        tmp, config = self.make_fixture("# Memory\n")
        self.addCleanup(tmp.cleanup)
        result = subprocess.run(
            [sys.executable, str(ROOT / "bin/check_bot_memory.py"), "--root", "", "--json"],
            capture_output=True,
            text=True,
            cwd=config.parent,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_config_keeps_relative_manual_and_rejects_escape(self):
        tmp, config = self.make_fixture("# Memory\n")
        self.addCleanup(tmp.cleanup)
        bot = config.parent / "example"
        (bot / "manuals").mkdir()
        (bot / "BOT_MANUAL.md").rename(bot / "manuals/guide.md")
        settings = json.loads(config.read_text())
        settings["manual_name"] = "manuals/guide.md"
        config.write_text(json.dumps(settings))
        result = self.cli("--config", config)
        self.assertEqual(result.returncode, 0, result.stdout)
        settings["manual_name"] = "../example/manuals/guide.md"
        config.write_text(json.dumps(settings))
        self.assertNotEqual(self.cli("--config", config).returncode, 0)

    def test_memory_links_match_only_one_fact_and_check_its_explicit_target(self):
        fact = "- 2020-01-01 迁移事实 `memory/topic.md`"
        digest = hashlib.sha256(fact.encode("utf-8")).hexdigest()
        tmp, config = self.make_fixture(f"# Memory\n{fact}  \n- 2020-01-01 other `memory/topic.md`\n")
        self.addCleanup(tmp.cleanup)
        bot = config.parent / "example"
        destination = config.parent / "external.md"
        destination.write_bytes(b"\xff")
        settings = json.loads(config.read_text())
        settings["bots"][0]["memory_links"] = {digest: {"memory/topic.md": str(destination)}}
        config.write_text(json.dumps(settings))
        (bot / "bot.json").write_text(json.dumps(settings["bots"][0]))
        (bot / "docs/README.md").write_text(fact)

        def broken(*flags):
            result = self.cli(*flags)
            self.assertEqual(result.returncode, 0, result.stdout)
            for private in (digest, "迁移事实", destination.name):
                self.assertNotIn(private, result.stdout + result.stderr)
            return [
                (Path(x["path"]).name, x["line"])
                for x in json.loads(result.stdout)["findings"]
                if x["code"] == "broken-local-reference"
            ]

        self.assertEqual(broken("--config", config), [("MEMORY.md", 3), ("README.md", 1)])
        for flags in (("--root", config.parent), ("--path", bot)):
            self.assertIn(("MEMORY.md", 2), broken(*flags))
        destination.unlink()
        (bot / "memory").mkdir()
        (bot / "memory/topic.md").touch()
        self.assertEqual(broken("--config", config), [("MEMORY.md", 2)])
        destination.mkdir()
        self.assertEqual(broken("--config", config), [])

    def test_root_scan_ignores_internal_directories(self):
        tmp, config = self.make_fixture(f"# Memory\n\n- {dt.date.today()} 一条事实。\n")
        self.addCleanup(tmp.cleanup)
        internal = Path(config).parent / "group-internal"
        internal.mkdir()
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "bin/check_bot_memory.py"),
                "--root",
                str(Path(config).parent),
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("group-internal", json.loads(result.stdout)["bots"])

    def test_duplicate_fact_is_reported_as_warning(self):
        tmp, config = self.make_fixture("# Memory\n\n- 2020-01-01 重复事实。\n- 2020-01-01 重复事实。\n")
        self.addCleanup(tmp.cleanup)
        result = self.run_check(config, "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["summary"]["errors"], 0)
        self.assertGreaterEqual(payload["summary"]["warnings"], 1)
        self.assertIn("duplicate-memory-fact", {x["code"] for x in payload["findings"]})

    def test_precheck_hook_runs_memory_check_when_enabled(self):
        tmp, config = self.make_fixture(f"# Memory\n\n- {dt.date.today()} 一条事实。\n")
        self.addCleanup(tmp.cleanup)
        result = subprocess.run(
            [
                str(ROOT / "bin/orca-bot-manual-hook"),
                "--config",
                str(config),
                "--bot",
                "example",
                "--strict",
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)["memory"]["checked"])

    def test_precheck_hook_blocks_memory_errors(self):
        tmp, config = self.make_fixture("# Memory\n\n- 没有日期。\n")
        self.addCleanup(tmp.cleanup)
        result = subprocess.run(
            [str(ROOT / "bin/orca-bot-manual-hook"), "--config", str(config), "--bot", "example", "--strict"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid-memory-fact", result.stdout + result.stderr)

    def test_malformed_fact_fails_strict(self):
        tmp, config = self.make_fixture("# Memory\n\n- 没有日期。\n")
        self.addCleanup(tmp.cleanup)
        result = self.run_check(config, "--strict", "--json")
        self.assertNotEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertIn("invalid-memory-fact", {x["code"] for x in payload["findings"]})


if __name__ == "__main__":
    unittest.main()
