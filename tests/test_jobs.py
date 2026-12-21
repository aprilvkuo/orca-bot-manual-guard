from copy import deepcopy
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))

from guard_audit import prefix  # noqa: E402
from guard_jobs import apply_job, plan_job, was_advisory  # noqa: E402


def check(cmd, timeout=19):
    return dict(command=cmd, timeoutSeconds=timeout)


class JobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.hook = self.root / "hook with ' quote"
        self.hook.write_text("#!/bin/sh\nexit 3\n")
        self.hook.chmod(0o700)
        self.config = dict(
            root=str(self.root),
            bots=[dict(name="demo", path=".")],
            automation_hook=str(self.hook),
            advisory_pattern="rescue",
        )
        self.title = "Plan 'quo' && $(touch oops)"
        self.row = dict(id="job", name=self.title, bot=dict(botId="abc"), enabled=True, precheck=None)
        self.conf = self.root / "a ' b"
        self.expected = prefix(self.config, "demo", self.title, config_file=self.conf)

    def plan(self, original):
        row = dict(self.row, precheck=original)
        planned = plan_job(self.config, "demo", row, self.conf)
        self.assertIsNone(plan_job(self.config, "demo", dict(row, precheck=planned), self.conf))
        return planned

    def test_basic_legacy_and_renames(self):
        self.assertEqual(self.plan(None), check(self.expected, 60))
        tail = "python script.py 'two words' && echo ok"
        for guard in (
            "",
            shlex.quote(str(self.hook)) + " --bot old && ",
            "/old/bin/orca-bot-manual-hook --bot=other --task=old && ",
            prefix(self.config, "demo", "old ' && title") + " && ",
        ):
            self.assertEqual(self.plan(check(guard + tail)), check(self.expected + " && " + tail))

    def test_status_output_and_shell_boundaries(self):
        for tail in (
            "false || echo ran; exit 42",
            "false\necho ran\nexit 42",
            "echo 'test' | cat && echo ran && exit 42",
            "echo ran; exit 42 # comment",
        ):
            for advisory in (False, True):
                self.config["advisory_ids"] = ["job"] if advisory else []
                result = self.plan(check(tail))
                self.assertIn(tail, result["command"])
                proc = subprocess.run(
                    ["/bin/sh", "-c", result["command"]], cwd=self.root, capture_output=True
                )
                self.assertEqual(proc.returncode, 42 if advisory else 3)
                self.assertEqual(b"ran" in proc.stdout, advisory)
                self.assertFalse((self.root / "oops").exists())

    def test_background_operator_beside_escaped_ampersand(self):
        command = self.plan(check(r"echo \&& echo ran"))["command"]
        proc = subprocess.run(["/bin/sh", "-c", command], cwd=self.root, capture_output=True)
        self.assertEqual((proc.returncode, proc.stdout), (3, b""))

    def test_successful_strict_hook_preserves_status_and_stdout(self):
        self.hook.write_text("#!/bin/sh\nexit 0\n")
        command = self.plan(check("false || echo ran; exit 19"))["command"]
        proc = subprocess.run(["/bin/sh", "-c", command], cwd=self.root, capture_output=True)
        self.assertEqual((proc.returncode, proc.stdout), (19, b"ran\n"))

    def test_safety_on_rename(self):
        old = prefix(self.config, "demo", "rescue (old)") + " && test -f file"
        self.assertTrue(was_advisory(self.config, dict(self.row, precheck=check(old))))
        self.config["advisory_ids"] = ["job"]
        proposed = self.plan(check(old))
        self.assertEqual(
            proposed, check(prefix(self.config, "demo", self.title, True, self.conf) + " && test -f file")
        )

    def test_ambiguous_and_unsafe(self):
        for original in (
            check(" "),
            check("secret", True),
            check("echo\0x"),
            check("secret", 0),
            check("echo " + self.expected),
            check(self.expected + " && "),
            check(self.expected + " && " + self.expected),
            check(self.expected + " ; echo secret"),
            check(self.expected + " --strict"),
            {"command": "secret"},
        ):
            with self.assertRaises(ValueError) as error:
                plan_job(self.config, "demo", dict(self.row, precheck=original))
            self.assertNotIn("secret", str(error.exception))


class EditTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(
            id="job", name="review", bot={"botId": "abc"}, enabled=True, precheck=None, prompt="secret"
        )
        self.live = deepcopy(self.row)
        self.proposed = check("new")
        self.edits = []
        self.fail_edit = False
        self.after = {}

    def call(self, *args):
        self.assertEqual(args[:4], ("automations", args[1], "--id", "job"))
        if args[1] == "edit":
            self.edits.append(args[4:])
            self.live.update(
                precheck=check(args[5], int(args[7])) if args[5] else None, updatedAt=2, nextRunAt=3
            )
            if len(self.edits) == 1:
                self.live.update(self.after)
                if self.fail_edit:
                    raise TimeoutError("secret")
        else:
            self.assertEqual(args[1], "show")
        return dict(automation=deepcopy(self.live))

    def test_success_and_lost_response(self):
        for fail in (False, True):
            self.setUp()
            self.fail_edit = fail
            apply_job(self.call, self.row, self.proposed)
            self.assertEqual(self.edits, [("--precheck", "new", "--precheck-timeout", "19")])
            self.assertEqual(self.live["precheck"], self.proposed)

    def test_concurrent_change_before_or_after(self):
        self.live["name"] = "changed"
        with self.assertRaises(RuntimeError):
            apply_job(self.call, self.row, self.proposed)
        self.assertFalse(self.edits)
        self.live = deepcopy(self.row)
        self.after = dict(precheck=check("somebody else"))
        with self.assertRaises(RuntimeError):
            apply_job(self.call, self.row, self.proposed)
        self.assertEqual(len(self.edits), 1)

    def test_readback_failure_never_retries_edit_or_blindly_rolls_back(self):
        def failing(*args):
            if self.edits:
                raise TimeoutError("secret")
            return self.call(*args)

        with self.assertRaisesRegex(RuntimeError, "readback unavailable"):
            apply_job(failing, self.row, self.proposed)
        self.assertEqual(len(self.edits), 1)

    def test_failed_verify_restores_only_precheck(self):
        for original in (None, check("secret", 59)):
            self.setUp()
            self.live["precheck"] = self.row["precheck"] = original
            self.after = dict(enabled=False)
            with self.assertRaises(RuntimeError) as error:
                apply_job(self.call, self.row, self.proposed)
            self.assertNotIn("secret", str(error.exception))
            self.assertEqual(self.live["precheck"], original)
            self.assertFalse(self.live["enabled"])
            self.assertEqual(len(self.edits), 2)
