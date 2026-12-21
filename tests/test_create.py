import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, call

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))

from check_bot_manuals import load_config  # noqa: E402
from guard_audit import prefix  # noqa: E402
from guard_create import create_job  # noqa: E402


class CreateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.identity = self.root / "bot" / "bot.json"
        self.identity.parent.mkdir()
        self.identity.write_text('{"name":"demo bot","id":"bot-1","agent":"codex"}')
        self.path = self.root / "my config.json"
        self.path.write_text(
            json.dumps(
                {
                    "root": ".",
                    "bots": [{"name": "demo bot", "path": "bot"}],
                    "automation_hook": "/example/path with spaces/orca-bot-manual-hook",
                }
            )
        )
        self.config = load_config(self.path)
        self.title = "Daily 'report' $HOME"
        self.base = ["--name", self.title, "--bot", "demo bot", "--prompt", "private prompt\nsecond line"]
        self.schedule = ["--trigger", "0 9 * * 1-5"]
        self.command = prefix(self.config, "demo bot", self.title, config_file=self.path)
        self.row = {
            "id": "job-1",
            "name": self.title,
            "bot": {"botId": "bot-1"},
            "enabled": True,
            "precheck": {"command": self.command, "timeoutSeconds": 60},
        }

    def test_first_create_already_has_guard(self):
        args = self.base + self.schedule + ["--agent", "codex", "--results-to", "none"]
        orca = Mock(side_effect=[{"automation": {"id": "job-1"}}, {"automation": self.row}])
        result = create_job(self.config, self.path, args, orca)
        self.assertEqual(result, {"id": "job-1"})
        self.assertEqual(
            orca.call_args_list,
            [
                call("automations", "create", *args, "--precheck", self.command, "--precheck-timeout", "60"),
                call("automations", "show", "--id", "job-1"),
            ],
        )

    def test_once_preserves_business_precheck_and_deadline(self):
        args = self.base + ["--once", "--by", "2027-02-01T12:30:00+08:00", "--runs-in", "chat:4"]
        guarded = self.command + " && test -s '/path with spaces'"
        self.row["precheck"] = {"command": guarded, "timeoutSeconds": 75}
        orca = Mock(side_effect=[{"automation": {"id": "job-1"}}, {"automation": self.row}])
        supplied = ["--precheck", "test -s '/path with spaces'", "--precheck-timeout", "75"]
        self.assertEqual(create_job(self.config, self.path, args + supplied, orca), {"id": "job-1"})
        self.assertEqual(
            orca.call_args_list,
            [
                call("automations", "create", *args, "--precheck", guarded, "--precheck-timeout", "75"),
                call("automations", "show", "--id", "job-1"),
            ],
        )

    def test_rejects_ambiguous_or_unsupported_arguments_before_any_create(self):
        valid = self.base + self.schedule
        bad = [
            self.base,
            self.base + ["--once"],
            self.base + ["--by", "12:00"],
            self.base + ["--on", "github.issue"],
            self.base[2:] + self.schedule,
            self.base[:2] + self.base[4:] + self.schedule,
            self.base[:4] + self.schedule,
            valid + ["--once", "--by", "12:00"],
            valid + ["--schedule", "daily"],
            valid + ["--bot", "demo bot"],
            valid + ["--name", "private name"],
            valid + ["--enabled", "--disabled"],
            valid + ["--environment", "other"],
            valid + ["--pairing-code", "private token"],
            valid + ["--host", "other"],
            valid + ["--provider", "codex"],
            valid + ["--json"],
            valid + ["--bot=other"],
            valid + ["--precheck", "--environment", "other"],
            valid + ["--precheck", "  "],
            valid + ["--precheck", "foo", "--precheck", "bar"],
            valid + ["--precheck-timeout", "0"],
            valid + ["--precheck-timeout", "private token"],
            valid + ["--precheck-timeout"],
            valid + ["--unknown", "private token"],
        ]
        for n, args in enumerate(bad):
            with self.subTest(case=n):
                orca = Mock(return_value={"automation": self.row})
                with self.assertRaises(ValueError) as cm:
                    create_job(self.config, self.path, args, orca)
                self.assertNotIn("private", str(cm.exception))
                orca.assert_not_called()

    def test_wrong_local_owner_stops_before_create(self):
        self.identity.write_text('{"name":"other","id":"bot-1","agent":"codex"}')
        orca = Mock(return_value={"automation": self.row})
        with self.assertRaises(ValueError):
            create_job(self.config, self.path, self.base + self.schedule, orca)
        orca.assert_not_called()

    def test_unconfirmed_result_never_retries_or_deletes(self):
        ok = {"automation": {"id": "job-1"}}
        cases = [
            [ValueError("private error")],
            [{}],
            [{"id": "--help"}],
            [ok, OSError("private error")],
            [ok, {}],
        ]
        for change in [
            {"id": "other"},
            {"bot": {"botId": "other"}},
            {"name": "private"},
            {"executionTargetType": "ssh"},
            {"enabled": False},
            {"precheck": None},
            {"precheck": {"command": self.command + " && true", "timeoutSeconds": 60}},
            {"precheck": {"command": self.command, "timeoutSeconds": 10}},
        ]:
            cases.append([ok, {"automation": {**self.row, **change}}])
        for n, replies in enumerate(cases):
            with self.subTest(case=n):
                orca = Mock(side_effect=replies)
                with self.assertRaisesRegex(ValueError, "verify") as cm:
                    create_job(self.config, self.path, self.base + self.schedule, orca)
                self.assertNotIn("private", str(cm.exception))
                actions = [item.args[1] for item in orca.call_args_list]
                self.assertEqual(actions, ["create", "show"][: len(replies)])

    def test_existing_guard_not_duplicated(self):
        orca = Mock(side_effect=[{"id": "job-1"}, {"automation": self.row}])
        args = self.base + self.schedule + ["--precheck", self.command]
        result = create_job(self.config, self.path, args, orca)
        self.assertEqual(result, {"id": "job-1"})
        self.assertEqual(orca.call_args_list[0].args.count(self.command), 1)

    def test_disabled_advisory_keeps_explicit_timeout(self):
        self.config["advisory_pattern"] = "Daily"
        self.row["enabled"] = False
        command = prefix(self.config, "demo bot", self.title)
        self.row["precheck"] = {"command": command, "timeoutSeconds": 91}
        orca = Mock(side_effect=[{"id": "job-1"}, {"automation": self.row}])
        args = self.base + ["--schedule", "daily", "--time", "08:30", "--disabled"]
        result = create_job(self.config, None, args + ["--precheck-timeout", "91"], orca)
        self.assertEqual(result, {"id": "job-1"})
        self.assertIn("--advisory", command)
        self.assertEqual(
            orca.call_args_list[0],
            call("automations", "create", *args, "--precheck", command, "--precheck-timeout", "91"),
        )
