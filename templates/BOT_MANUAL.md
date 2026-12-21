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
- 文档检查：待检查
- 路由探针：未执行
- 最近同步：YYYY-MM-DD HH:MM TZ
<!-- bot-manual:runtime:end -->

## 6. 维护与验证

- 验证命令：`check_bot_manuals.py --strict`
- 回滚：恢复文档备份，不直接修改平台托管文件
