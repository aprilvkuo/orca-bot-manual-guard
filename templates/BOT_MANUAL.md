# <Bot 名称> Bot 手册

更新时间：YYYY-MM-DD

## 1. 职责

<!-- 用 1–3 句写清楚这个 Bot 负责什么。 -->

## 2. 默认路由

- 主控：<agent / model>
- 日常自动化：<agent / model>
- 重要辅助：<model 或“不使用”>
- 失败处理：<明确的 fallback 或“失败即报告”>

## 3. 边界与纪律

- <范围、审批门禁、资源和安全边界>

## 4. 配套文档

- `SOUL.md`：身份与行为边界
- `MEMORY.md`：长期事实索引
- `MODEL_ROUTING.md`：模型路由细节
- `skills/`：具体 SOP

## 5. 运行时状态

<!-- bot-manual:runtime:start -->
- Orca Bot：待检查
- 文档检查：待检查
- 路由探针：未执行
- 最近同步：YYYY-MM-DD HH:MM TZ
<!-- bot-manual:runtime:end -->

## 6. 验证与回滚

- 验证命令：`check_bot_manuals.py --strict`
- 回滚：恢复文档备份，不直接修改平台托管文件
