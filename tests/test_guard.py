import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp, self.config = self.make_fixture()
        self.addCleanup(tmp.cleanup)
        self.bot = self.config.parent / "example"
        self.manual = self.bot / "BOT_MANUAL.md"
        self.memory = self.bot / "MEMORY.md"
        self.memory.write_text("# Memory\n", encoding="utf-8")
        self.data = json.loads(self.config.read_text(encoding="utf-8"))
        self.data.update(root=".", memory_check=True)

    def cli(self, *args, script="orca-bot-manual-hook", option=("--config", "~/config.json")):
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        return subprocess.run(
            [str(ROOT / "bin" / script), *option, *args],
            env=dict(os.environ, HOME=str(self.config.parent)),
            capture_output=True,
            text=True,
        )

    def make_fixture(self):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        bot = root / "example"
        bot.mkdir()
        (bot / "BOT_MANUAL.md").write_text(
            "# example Bot 手册\n\n更新时间：2026-12-21\n\n"
            "## 1. 职责\n\n```text\ndocs/\n└── README.md\n```\n\n## 2. 默认路由\n\nA\n\n"
            "## 3. 边界与纪律\n\nA\n\n## 4. 配套文档\n\nA\n\n"
            "## 5. 运行时状态\n\n<!-- bot-manual:runtime:start -->\nA\n<!-- bot-manual:runtime:end -->\n\n"
            "## 6. 验证与回滚\n\nA\n",
            encoding="utf-8",
        )
        (bot / "docs").mkdir()
        (bot / "docs" / "README.md").write_text("# docs\n", encoding="utf-8")
        config = root / "config.json"
        config.write_text(
            json.dumps(
                {
                    "root": str(root),
                    "bots": [{"name": "example", "path": "example"}],
                    "required_sections": [
                        "## 1. 职责",
                        "## 2. 默认路由",
                        "## 3. 边界与纪律",
                        "## 4. 配套文档",
                        "## 5. 运行时状态",
                        "## 6. 验证与回滚",
                    ],
                }
            ),
            encoding="utf-8",
        )
        return tmp, config

    def test_valid_manual(self):
        result = self.cli(script="check_bot_manuals.py")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_scoped_reference_rules_are_validated_and_rechecked_in_hook(self):
        import hashlib

        line = "- 2020-02-03 Moved `memory/job.md`"
        self.memory.write_text("# Memory\n" + line + "\n")
        key = hashlib.sha256(line.encode()).hexdigest()
        bot = self.data["bots"][0]
        for links in (["bad"], {"wrong": {}}, {key: {"memory/job.md": "relative"}}):
            bot["memory_links"] = links
            self.assertEqual(self.cli().returncode, 2)
        target = self.config.parent / "moved.md"
        target.write_text("test")
        bot["memory_links"] = {key: {"memory/job.md": str(target)}}
        report = self.cli("--json")
        self.assertEqual(report.returncode, 0)
        self.assertNotIn("broken-local-reference", report.stdout)
        target.unlink()
        self.assertIn("broken-local-reference", self.cli("--json").stdout)

    def test_route_default_and_history_are_distinct(self):
        self.data["forbidden_in_default_route"] = ["optional-tool"]
        bot = self.data["bots"][0]
        bot.update(route_file="ROUTE.md", important=True, forbidden_patterns=["^aux: shared$"])
        route = self.bot / "ROUTE.md"
        route.write_text("optional-tool 不在默认链路。\naux: dedicated\n")
        self.assertEqual(self.cli().returncode, 0)
        route.write_text("optional-tool 不在默认链路。\naux: shared\n")
        self.assertEqual(self.cli().returncode, 3)
        route.write_text("optional-tool 不在默认链路。但回退 optional-tool")
        self.assertEqual(self.cli().returncode, 3)

    def test_empty_or_invalid_settings_fail_closed(self):
        for key, val in (
            ("audit_state", ""),
            ("advisory_ids", "A"),
            ("advisory_pattern", "("),
            ("all_bots", "true"),
            ("automation_hook", False),
        ):
            self.data[key] = val
            self.assertEqual(self.cli().returncode, 2)
            del self.data[key]

    def test_config_is_relative_to_file_and_selects_real_target(self):
        for args, rc in [((), 0), (("--bot", "unknown"), 2), (("--bot", ""), 2)]:
            with self.subTest(args=args):
                result = self.cli(*args, script="check_bot_manuals.py")
                self.assertEqual(result.returncode, rc, result.stdout + result.stderr)

    def test_config_rejects_unsafe_or_ambiguous_targets(self):
        target = self.data["bots"][0]
        for overrides in (
            {"root": ""},
            {"memory_check": "false"},
            {"manual_name": "../outside.md"},
            {"bots": []},
            {"bots": [target, dict(target, name="other")]},
            {"bots": [target, dict(target, path="other")]},
            {"bots": [dict(target, name=" ")]},
            {"bots": [dict(target, path="../example")]},
            {"bots": [dict(target, route_file="/tmp/route")]},
            {"strict_commands": ["oops"]},
            {"bots": [dict(target, health_command=[])]},
            {"bots": [dict(target, required_patterns=["("])]},
        ):
            with self.subTest(overrides=overrides):
                original = self.data
                self.data = dict(original, **overrides)
                result = self.cli(script="check_bot_manuals.py")
                self.data = original
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)

    def test_hook_reads_one_config_and_preserves_business_stdout(self):
        result = self.cli("--bot", "example")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.memory.write_text("# Memory\n- private_record\n")
        for option in (("--config", "~/config.json"), ("--config=~/config.json",)):
            result = self.cli("--json", option=option)
            self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
            report = json.loads(result.stdout)
            self.assertFalse(report["ok"])
            self.assertTrue(report["memory"]["checked"])
            self.assertEqual(report["memory"]["summary"]["errors"], 1)
            self.assertEqual(report["memory"]["findings"][0]["code"], "invalid-memory-fact")
            self.assertNotIn("private_record", result.stdout + result.stderr)
        self.data["memory_check"] = False
        result = self.cli("--json")
        self.assertFalse(json.loads(result.stdout)["memory"]["enabled"])
        self.assertEqual(result.returncode, 0)

    def test_advisory_continues_only_for_document_issues(self):
        self.memory.write_text("# Memory\n- private_record\n")
        result = self.cli("--advisory")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("invalid-memory-fact", result.stderr)
        self.assertNotIn("private_record", result.stderr)
        self.manual.unlink()
        result = self.cli("--advisory", "--json")
        self.assertEqual(result.returncode, 0)
        self.assertFalse(json.loads(result.stdout)["ok"])
        for option in (("--bot", "unknown"), ("--co", "~/config.json"), ("--update",)):
            self.assertEqual(self.cli("--advisory", *option).returncode, 2)
        self.data["strict_commands"] = [[sys.executable, "-c", "print('private_log'); exit(1)"]]
        result = self.cli("--advisory", "--strict")
        self.assertEqual(result.returncode, 3)
        self.assertNotIn("private_log", result.stdout + result.stderr)
        self.assertIn("exit=1", result.stderr)

    def test_routes_require_policy_but_exclude_negated_uses(self):
        self.data["forbidden_in_default_route"] = ["Legacy"]
        self.data["bots"][0].update(
            important=True, route_file="MODEL_ROUTING.md", required_patterns=[r"primary=fast\b"]
        )
        self.assertEqual(self.cli().returncode, 3)
        route = self.bot / "MODEL_ROUTING.md"
        route.write_text("禁止使用 Legacy\n")
        self.assertEqual(self.cli().returncode, 3)
        route.write_text("primary=fast\n禁止使用 Legacy\nLegacy 禁止回退\nNever use Legacy\n")
        self.assertEqual(self.cli().returncode, 0)
        route.write_text("primary=fast\n默认 Legacy，禁止其他工具\n")
        self.assertEqual(self.cli().returncode, 3)
        route.write_text("primary=fast\n禁止 Other，默认 legacy\n")
        self.assertEqual(self.cli().returncode, 3)

    def test_strict_alias_checks_validate_exit_and_typed_json(self):
        bot = self.data["bots"][0]
        bot["health_expect"] = {"has_alias": True, "fallback": False}
        for payload, code, expected in [
            ({"ok": True, "has_alias": True, "fallback": False}, 0, 0),
            ({"ok": True, "has_alias": True, "fallback": False}, 1, 3),
            ({"ok": True, "has_alias": 1, "fallback": False}, 0, 3),
            ({"ok": True, "has_alias": True}, 0, 3),
            ({"ok": False, "has_alias": True, "fallback": False}, 0, 3),
        ]:
            payload["detail"] = "private_log"
            bot["health_command"] = [sys.executable, "-c", f"print({json.dumps(payload)!r}); exit({code})"]
            with self.subTest(payload=payload, code=code):
                result = self.cli("--strict", "--advisory")
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertNotIn("private_log", result.stdout + result.stderr)
                if expected:
                    self.assertIn("alias", result.stderr)
        self.assertEqual(self.cli().returncode, 0)

    def configure_orca(self, agent="fast", paused=False):
        (self.bot / "bot.json").write_text('{"name":"example","agent":"fast"}')
        orca = self.config.parent / "orca"
        row = {"name": "example", "agent": agent, "paused": paused, "extra": "private_payload"}
        orca.write_text(
            "#!/usr/bin/env python3\nimport sys\nassert sys.argv[1:] == ['bot', 'list', '--json']\n"
            f"print({json.dumps({'result': {'bots': [row]}})!r})\n"
        )
        orca.chmod(0o700)
        self.data["orca_cli"] = str(orca)

    def test_strict_compares_orca_with_identity_and_snapshot(self):
        self.configure_orca()
        self.assertEqual(self.cli("--strict").returncode, 3)
        self.manual.write_text(
            self.manual.read_text().replace(
                "runtime:start -->\nA", "runtime:start -->\n- Orca Bot：active, agent=fast"
            )
        )
        result = self.cli("--strict")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.configure_orca(agent="other")
        result = self.cli("--strict")
        self.assertEqual(result.returncode, 3)
        self.assertNotIn("private_payload", result.stderr + result.stdout)
        self.configure_orca(paused=True)
        self.assertEqual(self.cli("--strict").returncode, 3)
        self.configure_orca()
        (self.bot / "bot.json").write_text('{"name":"other","agent":"fast"}')
        self.assertEqual(self.cli("--strict").returncode, 3)

    def test_updater_replaces_only_validated_block_and_preserves_content_date(self):
        self.configure_orca(agent="wrong")
        source = self.manual.read_bytes().replace(b"2026-12-21", b"2001-01-01").replace(b"\n", b"\r\n")
        self.manual.write_bytes(source)
        self.manual.chmod(0o640)
        for script, args in [
            ("orca-bot-manual-hook", ("--update",)),
            ("update_bot_manuals.py", ()),
            ("update_bot_manuals.py", ("--invalid",)),
        ]:
            self.assertNotEqual(self.cli(*args, script=script).returncode, 0)
            self.assertEqual(source, self.manual.read_bytes())
        self.configure_orca(paused=True)
        result = self.cli("--check", script="update_bot_manuals.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(source, self.manual.read_bytes())
        result = self.cli(script="update_bot_manuals.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        updated = self.manual.read_bytes()
        self.assertEqual(updated.split(b"runtime:start")[0], source.split(b"runtime:start")[0])
        self.assertEqual(updated.split(b"runtime:end")[1], source.split(b"runtime:end")[1])
        self.assertIn(b"paused, agent=fast", updated)
        self.assertIn("未执行".encode(), updated)
        self.assertEqual(self.manual.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.cli("--check", script="update_bot_manuals.py").returncode, 0)
        self.assertEqual(self.cli("--strict").returncode, 0)
        self.manual.write_bytes(updated + b"\n<!-- bot-manual:runtime:start -->")
        malformed = self.manual.read_bytes()
        self.assertNotEqual(self.cli(script="update_bot_manuals.py").returncode, 0)
        self.assertEqual(self.manual.read_bytes(), malformed)

    def test_task_matches_are_private_nonblocking_hints(self):
        journal = self.bot / "memory/journal/2026-12.md"
        journal.parent.mkdir(parents=True)
        journal.write_text("- 2026-12-01 | item #42 | done | Lunar v2 结果验收 private_record\n")
        result = self.cli("--task", "Lunar v2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("#42", result.stderr)
        self.assertNotIn("private_record", result.stderr)
        self.assertNotIn("Lunar", result.stderr)
        report = json.loads(self.cli("--task", "Lunar v2", "--json").stdout)
        self.assertEqual(
            report["matches"],
            [{"item": 42, "path": "memory/journal/2026-12.md", "line": 1, "bot": "example"}],
        )

    def test_json_argument_errors_do_not_echo_private_values(self):
        for option in (("--co", "private_value"), ("--update", "private_value")):
            result = self.cli("--json", *option)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("private_value", result.stdout + result.stderr)
            self.assertFalse(json.loads(result.stdout)["ok"])

    def test_missing_target_never_passes_advisory(self):
        self.data["bots"][0]["path"] = "not-a-bot"
        result = self.cli("--advisory", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(json.loads(result.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
