# Orca Bot Manual Guard

给 Orca Bot 自动化加一个本地预检。手册索引、长期记忆和近期完成记录由同一套 Python 脚本检查。支持多个 Agent 共用一个 Bot 目录。只依赖 Python 3.9+ 标准库，独立于模型和编辑器。

## 安装与边界

将 `bin/` 中的六个文件放在同一目录，保持可执行权限。先备份同名文件。按 [配置示例](config.example.json) 创建自己的配置，默认位置为 `~/.config/orca-bot-manual-guard/config.json`。本地配置、检查报告和 Bot 资料请留在仓库外。只加载可信配置，严格模式会执行其中指定的本机程序。

- `root` 可以是绝对路径或相对配置文件的路径。`bots[].path` 相对根目录，`name` 使用 Orca 显示名。启用覆盖检查时设置 `orca_cli`，并确保 `bot.json` 中有对应的 `id`、`name` 和 `agent`。
- 给每个 Bot 建立 `BOT_MANUAL.md` 和 `docs/README.md`。按 [统一模板](templates/BOT_MANUAL.md) 维护文档树。`SOUL.md` 管职责，`MEMORY.md` 存长期事实，`memory/` 存主题与日志。检查器不会改写上述文件。
- `route_file` 默认 `docs/10-routing.md`，可以指定另一个权威文件。重要 Bot 设置 `important: true`，用 `required_patterns` 和 `forbidden_patterns` 列出必须匹配和禁止匹配的正则表达式。`forbidden_in_default_route` 是分句提示，复杂否定句仍需人工复核。
- `automation_agents` 限定启用任务允许使用的 Agent，可与 Bot 默认值不同。`audit_checks` 可列出要核实的脚本或文档，例如 `[{"path":"scripts/run.py","pattern":"approved-alias"}]`。匹配文本只能提示配置漂移。

## 运行前

```sh
~/.local/bin/orca-bot-manual-hook --bot example --task 'Lunar v2 结果验收' --json
~/.local/bin/check_bot_memory.py --root ~/.orca/bots --bot example --json
~/.local/bin/guard_audit.py --prefix --bot example --task '完整的自动化名称'
```

将最后一行输出的完整前缀放在该任务的 precheck 最前面。有原命令时，使用 ` && ` 连接并保留原命令。配置路径参数 `--config` 要在生成前缀和巡检时保持一致。任务改名后重新生成。任务名会进入 Orca 的预检记录，请勿填入敏感内容。

| 情形 | 行为 |
|---|---|
| 普通 Hook | 本地检查，成功返回 0。诊断发往 stderr，业务 stdout 保持独立 |
| 配置、参数或目标错误 | 返回 2。拒绝缩写、未知 Bot 和空目标 |
| 文档和记忆结构异常 | 返回 3。警告不阻断。用 `--json` 查看是否启用、实际检查状态和定位信息 |
| 止损、回收、恢复 | 生成前缀时加 `--advisory`，同步设置 `advisory_ids` 或 `advisory_pattern`。前缀仅容忍检查器故障，后续业务条件及其退出码保留 |
| 手动和事件触发 | Orca 的 Run now 绕过定时预检。手动先运行 Hook，事件与一次性触发以真实运行记录为准 |

`memory_check: true` 时检查事实日期、顺序、重复日志、嵌套文档树和本地链接。超过 `memory_stale_days` 天只提示复核。跨 Bot 引用请写明确路径。查重从当前 Bot 的长期事实和最近 24 份完成日志中检索，每份最多 512 KiB。项目和版本标识要求匹配，并比较中文相邻字对。最多返回三条位置。核实产物、日期和验收结论后再决定是否重跑。相似度不会取消定时任务。

### 保留迁移前的历史记录

旧事实中的相对路径随 Bot 迁移时，可以在可信本机配置的对应 Bot 下设置 `memory_links`。外层键为原事实整行去除首尾空白、按 UTF-8 编码后的 SHA-256 小写十六进制值。内层键为行内代码中的旧路径，值为明确的绝对路径或 `~/` 路径。检查器仍会检查新目标是否存在。同一旧路径在其他事实中不会自动重定向。不要提交本机映射。

直接使用 `--root` 或 `--path` 只检查目录自身。要复现定时任务的映射，请使用默认配置或相同的 `--config`。

## 完成后与定期巡检

```sh
~/.local/bin/guard_tasks.py --path ~/.orca/bots/example --since-hours 24
~/.local/bin/guard_audit.py --json --strict
~/.local/bin/update_bot_manuals.py --check --strict
```

`guard_audit.py` 默认只读。它按 Bot ID 核对自动化的预检前缀、所属 Bot、提醒策略和 Agent，同时检查近期配置与脚本改动是否有对应说明。`all_bots: true` 还报告未配置的任务所属 Bot。覆盖检查只验证前缀，业务逻辑需另测。完成记录只有日期精度，文件时间和 Item 引用是复核线索。

建议创建一条每 15 分钟运行的 Orca 自动化。为它生成提醒模式前缀，再用 ` && ` 连接 `~/.local/bin/guard_audit.py --scheduled`。要求报告 Agent 只读新增问题。设置足够的 precheck 超时，并避免同一份状态文件并发运行。

- `--scheduled` 首次和每日首次核对运行态。每轮复核近 24 小时变动，中断超过一天时回溯至上次巡检。原子写入权限为 0600 的 `audit_state`，只保存检查定位、计数与状态。
- 有新问题时输出分类摘要并返回 0 以唤醒报告 Agent。无新增返回 1，Orca 显示 `skipped_precheck`。巡检自身异常时以 `audit-unavailable` 单独报告。首次上线可在终端先跑一次并审阅初始报告。
- 新增自动化缺预检时会提示，不会擅自改写。完成后把产物、版本和验证证据写回 Item，变更流程时更新对应主题文件与手册导航。

## 同步与验证

`--strict` 会比较 Orca 清单、本地身份与手册运行态，执行可选 `strict_commands` 及各 Bot 的 `health_command`。命令使用 argv 数组，别名探针超时 65 秒，要求退出 0 并返回包含 `{"ok":true}` 和 `health_expect` 中各字段的 JSON。别名可见性无法证明真实推理或故障切换。

显式执行 `update_bot_manuals.py --strict` 会在校验成功后同步运行态区块，逐文件原子写入。省略 `--strict` 时只核对结构和身份，探针标为未执行。内容复核日期由维护者填写。旧 Hook 的 `--update` 已移除。回滚时恢复同一版本的整套脚本、配置、手册和原预检。

```sh
python3 -m unittest discover -s tests -v
```

## 许可证

MIT
