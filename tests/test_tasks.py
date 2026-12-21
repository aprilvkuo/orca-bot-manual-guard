import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
import guard_tasks  # noqa: E402


class TaskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bot = Path(tmp.name)
        self.journal = "memory/journal/2026-12.md"

    def put(self, name, body, stamp=0):
        path = self.bot / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        os.utime(path, (stamp, stamp))

    def test_migrated_done_item_collapses_prs_and_keeps_body_private(self):
        self.put(
            self.journal,
            "- 2026-12-03 | item #5 | canceled | Lunar v2 结果验收\n"
            "- 2026-12-02 | item #4 (原 demo #2) | done | PR #1 | Lunar v2 结果验收 SECRET\n"
            "- 2026-12-02 | item #4 (原 demo #2) | done | PR #2 | Lunar v2 结果验收 SECRET\n",
        )
        result = guard_tasks.find_matches(self.bot, "lunar v2 结果验收")
        self.assertEqual(
            result, [{"path": self.journal, "item": 4, "date": "2026-12-02", "line": 2, "score": 100}]
        )

    def test_query_requires_project_version_and_target_even_if_words_reordered(self):
        self.put(
            self.journal,
            "- 2026-12-06 | item #4 | done | Lunar v1 月面着陆回放\n"
            "- 2026-12-05 | item #3 | done | Solar v2 月面着陆回放\n"
            "- 2026-12-04 | item #2 | done | Lunar v2 月面资源检测\n"
            "- 2026-12-03 | item #1 | done | Lunar-v2 已完成月面着陆回放\n",
        )
        result = guard_tasks.find_matches(self.bot, "月面着陆回放 lunar v2")
        self.assertEqual([r["item"] for r in result], [1])
        for weak in ("", "完成", "PR", "v2", "任务检查"):
            self.assertEqual(guard_tasks.find_matches(self.bot, weak), [])

    def test_memory_facts_supply_artifact_pointers_but_examples_are_ignored(self):
        self.put(
            "MEMORY.md",
            "# Memory\n- 2026-12-03 Lunar 成果汇总 artifacts/Lunar/SECRET.md\n"
            "```\n- 2026-12-04 Lunar 成果汇总\n```\n",
        )
        self.put(self.journal, "~~~\n- 2026-12-03 | item #1 | done | Lunar 成果汇总\n~~~\n")
        result = guard_tasks.find_matches(self.bot, "成果汇总 Lunar")
        self.assertEqual(
            result, [{"path": "MEMORY.md", "line": 2, "date": "2026-12-03", "score": 100, "item": None}]
        )

    def test_postcheck_distinguishes_changes_from_queries_and_reviewed_items(self):
        self.put(
            self.journal,
            "- 2026-12-02 | item #4 | done | 修改默认模型\n"
            "- 2026-12-03 | item #5 | done | 已切换默认模型 SECRET\n"
            "- 2026-12-03 | item #6 | done | 检查默认配置是否变更\n"
            "- 2026-12-03 | item #7 | done | 未修改默认配置\n"
            "- 2026-12-03 | item #8 | done | 更新脚本入口\n",
        )
        since = dt.datetime(2026, 12, 3).timestamp()
        self.put("docs/unrelated.md", "Nothing", since + 200)
        self.put("memory/notes.md", "Item #8 已完成", since + 100)
        self.assertEqual(
            guard_tasks.postcheck(self.bot, since),
            [{"code": "review-task-docs", "path": self.journal, "line": 2, "item": 5}],
        )
        self.put("MODEL_ROUTING.md", "model", since + 100)
        self.assertEqual(guard_tasks.postcheck(self.bot, since), [])

    def test_postcheck_compares_script_and_config_to_relevant_docs_only(self):
        self.put("skills/news/scripts/run.py", "SECRET", 20)
        self.put("bot.json", "{}", 15)
        self.put("docs/news.md", "run.py", 18)
        self.put("MODEL_ROUTING.md", "model", 19)
        self.put("BOT_MANUAL.md", "automatic timestamp", 25)
        self.assertEqual(
            guard_tasks.postcheck(self.bot, 10),
            [{"path": "skills/news/scripts/run.py", "code": "review-file-docs"}],
        )
        self.put("docs/news.md", "run.py", 21)
        self.assertEqual(guard_tasks.postcheck(self.bot, 10), [])

    def test_cli_returns_json_and_rejects_missing_bot_without_echoing_query(self):
        self.put(self.journal, "- 2026-12-03 | item #1 | done | Lunar SECRET\n")
        cmd = [sys.executable, str(BIN / "guard_tasks.py"), "--task", "Lunar SECRET", "--path"]
        run = subprocess.run(cmd + [str(self.bot)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0)
        self.assertNotIn("SECRET", run.stdout + run.stderr)
        self.assertIn('"item"', run.stdout)
        self.assertEqual(json.loads(run.stdout)["matches"][0]["item"], 1)
        bad = subprocess.run(cmd + [str(self.bot / "absent")], capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertNotIn("SECRET", bad.stdout + bad.stderr)

    def test_unrelated_pr_reference_does_not_hide_entrypoint_review(self):
        self.put(self.journal, "- 2026-12-03 | item #3 | done | 变更脚本入口\n")
        self.put("docs/notes.md", "PR #3", 1796300000)
        result = guard_tasks.postcheck(self.bot, 0)
        self.assertEqual([r["item"] for r in result], [3])
