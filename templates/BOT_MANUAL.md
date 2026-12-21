# <Bot 名称> Bot 手册

更新时间：YYYY-MM-DD

## 1. 这份手册怎么用

<!-- 说明先读哪个文件，以及这个 Bot 的文档树如何分流。 -->

## 2. 文档树

```text
docs/
├── README.md
├── 00-overview.md
├── 10-routing.md
└── 90-sources.md
```

## 3. 快速检索

| 问题 | 先读 |
|---|---|
| 负责范围 | `docs/00-overview.md` |
| 模型路由 | `docs/10-routing.md` |
| 资料来源 | `docs/90-sources.md` |

## 4. 权威来源边界

- `SOUL.md`：身份、职责和行为边界
- `MEMORY.md`：长期事实索引
- `bot.json`：平台托管的 Bot 身份配置
- `docs/`：流程说明和检索导航

## 5. 运行时状态

<!-- bot-manual:runtime:start -->
- Orca Bot：待检查
- 文档结构检查：待检查
- 路由探针：未执行
- 最近同步：YYYY-MM-DD HH:MM TZ
<!-- bot-manual:runtime:end -->

## 6. 维护与验证

- 开始前运行 `orca-bot-manual-hook --bot '<Bot 名称>' --task '项目 目标 版本' --json`。核实已有成果的适用条件，重跑时在 Item 记录原因。
- 完成后把产物、版本和验收结果写回原 Item。入口变动时更新主题文档、文档地图和本手册的树。
- 内容复核后更新顶部日期。用 `update_bot_manuals.py --strict` 同步机器区块，使用 `--check` 只读核对。
- 定时任务使用手册预检。关键恢复任务使用提醒模式，保留业务条件和退出码。
- 已启用自动接入时，通过 `guard_onboard.py --create` 创建本机 Bot 定时任务，参数沿用 Orca 的 `--bot`、`--name`、`--trigger` 和 `--prompt`。从其他入口创建的任务由定期巡检补接。
- 回滚时恢复文档备份，保留平台托管文件和历史记忆。
