# Orca Bot Manual Guard

一个无依赖的 Orca Bot 手册检查与 precheck hook。它把每个 Bot 的运行规则放在独立的 `BOT_MANUAL.md`，在任务启动前检查章节、路由禁用项和机器维护区块。

这个项目不是 Orca 官方插件。它是一个可以放入 Orca automation `--precheck` 的独立工具包。

## 特点

- Python 标准库，无第三方运行依赖
- 配置驱动，支持多个 Bot 目录
- 只检查用户手册，不修改 `SOUL.md`、`MEMORY.md` 或 `bot.json`
- 可以在 Orca automation 启动前返回非零状态，阻止漂移的任务运行
- 运行态区块只由显式 `update` 命令更新

## 配置

```bash
cp config.example.json config.json
```

在 `config.json` 里填写手册根目录和 Bot 列表。`path` 是相对于 `root` 的目录名。

## 检查

```bash
python3 bin/check_bot_manuals.py --config config.json --strict
```

## 接入 Orca automation

把以下命令作为现有 precheck 的第一步。原 precheck 返回码仍然保留。

```text
bin/orca-bot-manual-hook --config /path/to/config.json && <existing-precheck>
```

只做文档检查时不访问网络。`--strict` 可以额外启用配置文件里定义的运行态命令。

注意：Orca 的显式 `Run now` 会绕过 automation precheck，这是 Orca 的运行语义。要验证这种手动运行，先单独执行 hook。

## 同步机器区块

```bash
python3 bin/update_bot_manuals.py --config config.json
```

同步脚本只改写 `bot-manual:runtime` 标记之间的内容和更新时间。

## 许可证

MIT
