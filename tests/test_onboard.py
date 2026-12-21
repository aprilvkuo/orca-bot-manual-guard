"""Isolated registration and scheduled reconciliation tests."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))


class Onboarding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.root = self.d / "bots"
        self.root.mkdir()
        self.cli = self.d / "orca"
        self.cli.write_text(
            "#!"
            + sys.executable
            + """
import sys,json
from pathlib import Path
d=Path(__file__).parent
args=sys.argv[1:]
assert args[-3:]==['--environment','local','--json']
rows=json.loads((d/'rows').read_text())
jobs=json.loads((d/'jobs').read_text())
key=args[:2]
if key==['bot','list']:
    result=dict(bots=rows)
elif key==['automations','list']:
    result=dict(automations=jobs)
elif key==['automations','create']:
    def opt(k):return args[args.index(k)+1]
    assert not jobs
    assert "--task" in opt("--precheck")
    job=dict(id="created",name=opt("--name"),bot=dict(botId=next(b['id'] for b in rows if b['name']==opt("--bot"))),
             prompt=opt("--prompt"),enabled=True,precheck=dict(command=opt("--precheck"),timeoutSeconds=int(opt("--precheck-timeout"))))
    (d/'jobs').write_text(json.dumps([job]))
    result=dict(automation=job)
else:
    job=next(x for x in jobs if x['id']==args[args.index('--id')+1])
    if key==['automations','edit']:
        pc=args[args.index('--precheck')+1]
        job['precheck']=dict(command=pc,timeoutSeconds=int(args[args.index('--precheck-timeout')+1])) if pc else None
        (d/'jobs').write_text(json.dumps(jobs))
        with (d/'edits').open('a') as f:f.write('x')
    else: assert key==['automations','show']
    result=dict(automation=job)
print(json.dumps(dict(ok=True,result=result)))
"""
        )
        self.cli.chmod(0o700)
        self.config = self.d / "config.json"
        self.settings = dict(
            root="bots",
            bots=[dict(name="Alpha", path="a")],
            orca_cli=str(self.cli),
            automation_hook=str(BIN / "orca-bot-manual-hook"),
            memory_check=True,
            all_bots=True,
            audit_state=str(self.d / "report"),
            onboard_index="a/INDEX.md",
            auto_onboard=True,
            advisory_pattern="recovery",
        )
        self.index = self.root / "a/INDEX.md"
        self.a = dict(id="id-a", name="Alpha", agent="example", paused=False)
        self.b = dict(id="id-b", name="Beta 乙", agent="example", paused=False)
        self.rows = [self.a, self.b]
        self.jobs = [
            dict(
                id="sample",
                name="report",
                enabled=False,
                bot=dict(botId="id-b"),
                precheck=dict(command="echo business", timeoutSeconds=77),
                executionTargetType="local",
                prompt="HIDDEN",
            )
        ]
        for folder, b in [("a", self.a), ("folder", self.b)]:
            p = self.root / folder
            p.mkdir()
            (p / "bot.json").write_text(json.dumps(b))
            (p / "MEMORY.md").write_text("# Memory\n")
            (p / "SOUL.md").write_text("untouched")
        self.index.write_text("Author\n<!-- guard:bots:start -->\nstale\n<!-- guard:bots:end -->\nFooter\n")
        (self.root / "group-test").mkdir()
        self.config.write_text(json.dumps(self.settings))
        self.publish()

    def publish(self):
        (self.d / "rows").write_text(json.dumps(self.rows))
        (self.d / "jobs").write_text(json.dumps(self.jobs))

    def run_guard(self, *args, script="guard_onboard.py"):
        p = subprocess.run(
            [sys.executable, str(BIN / script), "--config", str(self.config), *args],
            cwd=self.d,
            capture_output=True,
            text=True,
            env=dict(os.environ, HOME=str(self.d)),
        )
        self.assertNotIn("HIDDEN", p.stdout + p.stderr)
        return p

    def test_create_entrypoint_first_run(self):
        self.jobs = []
        self.publish()
        p = self.run_guard(
            "--create",
            "--bot",
            "Beta 乙",
            "--name",
            "safety recovery",
            "--trigger",
            "daily",
            "--time",
            "08:00",
            "--prompt",
            "HIDDEN",
            "--precheck",
            "echo original",
            "--precheck-timeout",
            "35",
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads(p.stdout)["created"], {"id": "created"})
        (job,) = json.loads((self.d / "jobs").read_text())
        pc = job["precheck"]
        self.assertIn("--advisory", pc["command"])
        self.assertEqual(pc["timeoutSeconds"], 35)
        result = subprocess.run(["/bin/sh", "-c", pc["command"]], cwd=self.d, capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "original\n", ""))
        self.assertEqual(self.run_guard("--apply").returncode, 0)
        self.assertFalse((self.d / "edits").exists())

    def test_same_name_different_id_must_not_gain_access(self):
        self.assertEqual(self.run_guard("--apply").returncode, 0)
        self.b["id"] = "different-id"
        (self.root / "folder/bot.json").write_text(json.dumps(self.b))
        self.publish()
        self.assertNotEqual(self.run_guard("--apply").returncode, 0)
        self.assertNotEqual(self.run_guard("--bot", "Beta 乙", script="orca-bot-manual-hook").returncode, 0)
        self.assertEqual((self.d / "edits").read_text(), "x")

    def test_plan_and_scheduled_opt_in(self):
        before = self.config.read_bytes()
        p = self.run_guard()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse((self.root / "folder/docs").exists())
        self.assertFalse((self.d / "edits").exists())
        self.settings["auto_onboard"] = False
        self.config.write_text(json.dumps(self.settings))
        self.run_guard("--scheduled", script="guard_audit.py")
        self.assertFalse((self.root / "folder/docs").exists())
        self.assertFalse((self.d / "edits").exists())
        self.settings["auto_onboard"] = True
        self.config.write_text(json.dumps(self.settings))
        self.run_guard("--json", script="guard_audit.py")
        self.assertFalse((self.d / "edits").exists())
        p = self.run_guard("--scheduled", script="guard_audit.py")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        report = json.loads((self.d / "report").read_text())
        self.assertEqual(report["coverage"]["covered"], 1)
        self.assertEqual(report["findings"], [])
        self.assertEqual((self.d / "edits").read_text(), "x")

    def test_enroll_and_repair_only_once(self):
        p = self.run_guard("--apply")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertGreaterEqual(len(list((self.root / "folder/docs").glob("*.md"))), 4)
        row = json.loads((self.d / "jobs").read_text())[0]
        self.assertFalse(row["enabled"])
        self.assertTrue(row["precheck"]["command"].endswith(" && echo business"))
        self.assertEqual(row["precheck"]["timeoutSeconds"], 77)
        row["name"] = "renamed"
        self.jobs = [row]
        self.publish()
        self.assertEqual(self.run_guard("--apply").returncode, 0)
        self.assertEqual(self.run_guard("--apply").returncode, 0)
        self.assertEqual((self.d / "edits").read_text(), "xx")
        cmd = json.loads((self.d / "jobs").read_text())[0]["precheck"]["command"]
        self.assertEqual(cmd.count("orca-bot-manual-hook"), 1)
        self.assertIn("renamed", cmd)
        self.assertNotIn("report", cmd)
        self.assertEqual((self.root / "folder/SOUL.md").read_text(), "untouched")
        self.assertEqual((self.root / "folder/MEMORY.md").read_text(), "# Memory\n")
        self.assertEqual(json.loads((self.root / "folder/bot.json").read_text()), self.b)

    def test_empty_or_bad_inventory_never_archives(self):
        for rows in [[], [self.a, self.a], [self.a, dict(self.b, id="id-a")]]:
            self.rows = rows
            self.publish()
            old = self.config.read_bytes()
            self.assertNotEqual(self.run_guard("--apply").returncode, 0)
            self.assertEqual(old, self.config.read_bytes())
            self.assertFalse((self.d / "edits").exists())

    def test_no_jobs_required_and_archive_on_confirmed_removal(self):
        self.jobs = []
        self.publish()
        p = self.run_guard("--apply")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Beta 乙", self.index.read_text())
        self.assertTrue(self.index.read_text().endswith("Footer\n"))
        self.assertEqual(len(json.loads(self.config.read_text())["bots"]), 2)
        self.assertFalse((self.root / "group-test/docs").exists())
        self.rows = [self.a]
        self.publish()
        self.run_guard("--apply")
        self.assertEqual(len(json.loads(self.config.read_text())["bots"]), 2)
        (self.root / "folder/bot.json").unlink()
        self.assertEqual(self.run_guard("--apply").returncode, 0)
        current = json.loads(self.config.read_text())
        self.assertEqual(len(current["bots"]), 1)
        self.assertEqual(current["archived_bots"][0]["id"], "id-b")
        self.assertNotIn("Beta 乙", self.index.read_text())
        self.assertTrue((self.root / "folder/BOT_MANUAL.md").exists())
        (self.root / "folder/bot.json").write_text(json.dumps(self.b))
        self.rows.append(self.b)
        self.publish()
        self.assertEqual(self.run_guard("--apply").returncode, 0)
        self.assertEqual(json.loads(self.config.read_text())["archived_bots"], [])

    def test_remote_and_unowned_jobs_untouched(self):
        self.jobs[0]["executionTargetType"] = "ssh"
        self.jobs.append(dict(id="workspace", name="demo", enabled=True, bot=None))
        self.publish()
        self.assertEqual(self.run_guard("--apply").returncode, 0)
        self.assertFalse((self.d / "edits").exists())

    def test_failed_write_rolls_back_without_clobber(self):
        import guard_onboard

        before = self.config.read_bytes()
        index = self.index.read_bytes()
        original = os.replace

        def reject(src, dest):
            if Path(dest) == self.config.resolve():
                raise OSError("forced")
            original(src, dest)

        with patch("os.replace", side_effect=reject), self.assertRaises(OSError):
            guard_onboard.reconcile(self.config, apply=True)
        self.assertEqual(before, self.config.read_bytes())
        self.assertEqual(index, self.index.read_bytes())
        self.assertFalse((self.root / "folder/BOT_MANUAL.md").exists())
        self.assertFalse((self.d / "edits").exists())

    def test_symlink_or_ambiguous_bot_is_not_enrolled(self):
        alias = self.root / "folder"
        shutil.move(str(alias), self.d / "outside")
        alias.symlink_to(self.d / "outside")
        self.assertNotEqual(self.run_guard("--apply").returncode, 0)
        self.assertFalse((self.d / "outside/docs").exists())
        self.assertFalse((self.d / "edits").exists())
