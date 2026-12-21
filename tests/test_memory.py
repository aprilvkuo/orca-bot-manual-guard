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
            "# example Bot 手册\n\n更新时间：2026-12-21\n\n"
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
        config.write_text(json.dumps({
            "root": str(root),
            "memory_check": True,
            "bots": [{"name": "example", "path": "example"}],
        }), encoding="utf-8")
        return tmp, config

    def run_check(self, config: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / "bin/check_bot_memory.py"), "--config", str(config), *args],
            capture_output=True, text=True,
        )

    def test_clean_memory_is_ok_and_read_only(self):
        tmp, config = self.make_fixture("# Memory\n\n- 2026-12-21 一条事实。\n")
        self.addCleanup(tmp.cleanup)
        before = (Path(config).parent / "example" / "MEMORY.md").read_bytes()
        result = self.run_check(config, "--strict", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["read_only"])
        self.assertEqual(before, (Path(config).parent / "example" / "MEMORY.md").read_bytes())

    def test_root_scan_ignores_internal_directories(self):
        tmp, config = self.make_fixture("# Memory\n\n- 2026-12-21 一条事实。\n")
        self.addCleanup(tmp.cleanup)
        internal = Path(config).parent / "group-internal"
        internal.mkdir()
        result = subprocess.run(
            [sys.executable, str(ROOT / "bin/check_bot_memory.py"), "--root", str(Path(config).parent), "--json"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("group-internal", json.loads(result.stdout)["bots"])

    def test_duplicate_fact_is_reported_as_warning(self):
        tmp, config = self.make_fixture("# Memory\n\n- 2026-12-21 重复事实。\n- 2026-12-21 重复事实。\n")
        self.addCleanup(tmp.cleanup)
        result = self.run_check(config, "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["summary"]["errors"], 0)
        self.assertGreaterEqual(payload["summary"]["warnings"], 1)
        self.assertIn("duplicate-memory-fact", {x["code"] for x in payload["findings"]})

    def test_precheck_hook_runs_memory_check_when_enabled(self):
        tmp, config = self.make_fixture("# Memory\n\n- 2026-12-21 一条事实。\n")
        self.addCleanup(tmp.cleanup)
        result = subprocess.run(
            [str(ROOT / "bin/orca-bot-manual-hook"), "--config", str(config), "--bot", "example", "--strict"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("BOT_MEMORY", result.stdout + result.stderr)

    def test_precheck_hook_blocks_memory_errors(self):
        tmp, config = self.make_fixture("# Memory\n\n- 没有日期。\n")
        self.addCleanup(tmp.cleanup)
        result = subprocess.run(
            [str(ROOT / "bin/orca-bot-manual-hook"), "--config", str(config), "--bot", "example", "--strict"],
            capture_output=True, text=True,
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
