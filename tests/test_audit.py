import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))


class GuardAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bot = self.root / "bots" / "example"
        (self.bot / "docs").mkdir(parents=True)
        (self.bot / "bot.json").write_text('{"id":"id-d","name":"demo bot","agent":"example"}')
        self.conf = self.root / "settings.json"
        self.rows = self.root / "rows.json"
        self.hook = self.root / "test hook"
        self.hook.write_text("#!/bin/sh\nexit 3\n")
        self.hook.chmod(0o700)
        self.task = "A 'task' $(touch oops) && false"
        self.cli = self.root / "fakecli"
        self.cli.write_text(
            "#!"
            + sys.executable
            + """
import json,sys
from pathlib import Path
if sys.argv[1:] == ['bot','list','--json']:
    with Path('checks').open('a') as out:
        out.write('x')
    print(json.dumps(dict(ok=True, result=dict(bots=[dict(name="demo bot",agent="example")]))))
    sys.exit(0)
assert sys.argv[1:] == ['automations','list','--json']
print(Path(__file__).with_name('rows.json').read_text())
"""
        )
        self.cli.chmod(0o700)
        self.config = {
            "root": "bots",
            "bots": [{"name": "demo bot", "path": "example"}],
            "orca_cli": str(self.cli),
            "automation_hook": str(self.hook),
            "audit_state": str(self.root / "report.json"),
        }
        self.conf.write_text(json.dumps(self.config))
        self.row = {
            "id": "line1",
            "name": self.task,
            "enabled": True,
            "bot": {"botId": "id-d"},
            "precheck": None,
        }

    def run_cli(self, *args):
        self.rows.write_text(json.dumps({"ok": True, "result": {"automations": [self.row]}}))
        return subprocess.run(
            [sys.executable, str(BIN / "guard_audit.py"), "--config", str(self.conf), *args],
            cwd=self.root,
            capture_output=True,
            text=True,
        )

    def test_critical_document_failure_preserves_business_rc_and_quotes(self):
        response = self.run_cli("--prefix", "--bot", "demo bot", "--task", self.task, "--advisory")
        self.assertEqual(response.returncode, 0, response.stderr)
        for rc in (0, 1, 42):
            p = subprocess.run(
                ["/bin/sh", "-c", response.stdout.strip() + " && echo done && exit " + str(rc)],
                cwd=self.root,
                text=True,
                capture_output=True,
            )
            self.assertEqual((p.returncode, p.stdout), (rc, "done\n"))
        self.assertFalse((self.root / "oops").exists())

    def test_scope_and_advisory_policy(self):
        self.config["advisory_ids"] = ["line1"]
        self.conf.write_text(json.dumps(self.config))
        args = ("--prefix", "--bot", "demo bot", "--task", self.task)
        prefix = self.run_cli(*args, "--advisory").stdout.strip()
        for cmd, count in [
            (self.run_cli(*args).stdout.strip(), 0),
            ("echo " + prefix, 0),
            (prefix + " && run-business", 1),
            (prefix, 1),
        ]:
            self.row["precheck"] = {"command": cmd}
            audit = json.loads(self.run_cli("--json").stdout)
            self.assertEqual(audit["coverage"]["covered"], count)
        self.assertFalse((self.root / "report.json").exists())

    def test_scheduled_dedup_no_content_daily_probes(self):
        self.row["prompt"] = "private text"
        first = self.run_cli("--scheduled")
        self.assertEqual(first.returncode, 0)
        self.assertIn("wrong-or-missing-hook", first.stdout)
        second = self.run_cli("--scheduled")
        self.assertEqual((second.returncode, second.stdout), (1, ""))
        self.assertEqual((self.root / "checks").read_text(), "x")
        path = self.root / "report.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for term in ("private text", "touch oops"):
            self.assertNotIn(term, path.read_text() + first.stdout)
        self.config["bots"][0]["automation_agents"] = ["expected"]
        self.config["bots"][0]["audit_checks"] = [{"path": "docs/procedure.md", "pattern": "approved"}]
        self.conf.write_text(json.dumps(self.config))
        self.assertEqual(
            set(json.loads(self.run_cli("--scheduled").stdout)["codes"]),
            {"unexpected-automation-agent", "source-drift"},
        )
        self.assertEqual(self.run_cli("--scheduled", "--strict").returncode, 1)
        self.assertEqual((self.root / "checks").read_text(), "xx")

    def test_strict_prefix_stops_business(self):
        prefix = self.run_cli("--prefix", "--bot", "demo bot", "--task", self.task).stdout.strip()
        p = subprocess.run(["/bin/sh", "-c", prefix + " && echo ran"], cwd=self.root, capture_output=True)
        self.assertEqual((p.returncode, p.stdout), (3, b""))

    def test_bad_inventory_is_not_a_pass(self):
        self.row["bot"] = {}
        p = self.run_cli("--json")
        self.assertIn("empty-inventory", p.stdout)
        self.assertEqual(p.returncode, 3)
        self.cli.unlink()
        self.assertIn("inventory-unavailable", self.run_cli("--json").stdout)

    def test_moved_lines_are_not_new_but_an_extra_occurrence_is(self):
        from guard_audit import newly_found

        old = dict(bot="demo", path="MEMORY.md", code="reference", line=1)
        moved = dict(old, line=2)
        extra = dict(old, line=5)
        self.assertEqual(newly_found([moved, extra], [old]), [extra])
        self.assertEqual(newly_found([dict(old, bot="other")], [old]), [dict(old, bot="other")])


if __name__ == "__main__":
    unittest.main()
