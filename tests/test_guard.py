import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]


class GuardTests(unittest.TestCase):
    def make_fixture(self):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        bot = root / "example"
        bot.mkdir()
        (bot / "BOT_MANUAL.md").write_text(
            "# example Bot 手册\n\n更新时间：2026-12-21\n\n"
            "## 1. 职责\n\nA\n\n## 2. 默认路由\n\nA\n\n"
            "## 3. 边界与纪律\n\nA\n\n## 4. 配套文档\n\nA\n\n"
            "## 5. 运行时状态\n\n<!-- bot-manual:runtime:start -->\nA\n<!-- bot-manual:runtime:end -->\n\n"
            "## 6. 验证与回滚\n\nA\n",
            encoding="utf-8",
        )
        (bot / "docs").mkdir()
        (bot / "docs" / "README.md").write_text("# docs\n", encoding="utf-8")
        config = root / "config.json"
        config.write_text(json.dumps({"root": str(root), "bots": [{"name": "example", "path": "example"}], "required_sections": ["## 1. 职责", "## 2. 默认路由", "## 3. 边界与纪律", "## 4. 配套文档", "## 5. 运行时状态", "## 6. 验证与回滚"]}), encoding="utf-8")
        return tmp, config

    def test_valid_manual(self):
        tmp, config = self.make_fixture()
        self.addCleanup(tmp.cleanup)
        result = subprocess.run([sys.executable, str(ROOT / "bin/check_bot_manuals.py"), "--config", str(config)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
