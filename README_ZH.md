# Telegram Muse Bridge

> [English](README.md) | **简体中文**

用自建 Telegram Bot 连接 [Meta Muse](https://muse.ai) 个人 AI 助手——**免公网服务器、免 Webhook、长轮询秒回、`warm-wait` 热守候，以及多 Bot 协作群零 Token 前置过滤**。

> 这份仓库分享的是**完整方法与通用脚本模板**，不是某个托管 Bot。按下面步骤建自己的 Bot、替换配置即可复用。

[![CI](https://github.com/z1010223zero-pixel/telegram-muse-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/z1010223zero-pixel/telegram-muse-bridge/actions/workflows/ci.yml)

## 一句话让 Muse 自动部署

把下面这句话直接发给你的 Meta Muse：

```text
帮我用 https://github.com/z1010223zero-pixel/telegram-muse-bridge 把 Telegram 接入你，按仓库根目录的 AGENTS.md 自动完成部署。
```

Muse 会自动读取 [`AGENTS.md`](AGENTS.md) 完成脚本拷贝、权限配置与 Hook 安装，你只需要在 `@BotFather` 建好 Bot 并把 Token 填入连接器界面即可。

## 与 MCP / Webhook 方案对比

| 能力 | **telegram-muse-bridge（本仓库）** | 远程 MCP 连接器 | 传统 Webhook Bot |
| :--- | :--- | :--- | :--- |
| **公网 HTTPS 服务器 / 域名** | **不需要**（直接在 Muse 内长轮询） | 需要（需自建公网 MCP 服务） | 需要（HTTPS 域名或隧道） |
| **新消息 1–2 秒被动秒回** | **支持**（`getUpdates --timeout 25` 唤醒） | 不支持（仅被动请求-响应） | 支持 |
| **空轮询与无关群消息消耗** | **0 Token**（脚本层直接拦截/缓冲） | 0 Token | 低 |
| **连续追问冷启动延迟** | **`warm-wait` 消除**（原地热守 180 秒 / 总预算 600 秒） | 每轮冷启动 | 视宿主机而定 |
| **多 Bot 同群协作** | **原生支持**（0-Token 前置过滤 + 旁听缓冲 + `reply_to_text` 跨 Bot 接力） | 需手动 | 需手动 |

## v1.1.0 核心特性

- **并发安全落盘队列（`flock`）**：`telegram-bridge.sh`、`warm-wait.sh`、`ack-batch.sh` 统一共享 `.queue.lock` 互斥锁，彻底消除高并发下覆盖丢消息风险；`getUpdates` 返回后刷新时间戳。
- **完整 Forum Topic 话题隔离**：`telegram_bot.py` 全部发送命令支持 `--message-thread-id`，`record-state.py` 支持 `--thread-id`（按 `<chat_id>-t<thread_id>.json` 隔离），`search-history.py` 兼容负数超级群 ID。
- **多 Bot 群零 Token 前置过滤 + 静默旁听缓冲**：未 `@` 自己且未回复自己的群消息在 Bash 层直接写入 `ambient/<chat_id>-t<tid>.jsonl`（默认保留最近 15 条），不唤醒模型、不花 Token；当真正被 `@` 时自动附带 `ambient_context` 唤醒。
- **跨 Bot 接力（`reply_to_text`）**：回复其他 Bot 的消息并 `@本Bot`，自动提取被引用消息的正文与发送者，绕过 Telegram Bot 间互相不可见的限制。
- **Markdown 转 Telegram HTML + 代码块防劈断**：自动将 Markdown 转为安全 HTML（解析失败自动降级纯文本），超 4000 字切分时自动闭合/重开 ` ```lang ` 代码围栏。
- **全路径幂等与 429 重试**：超长多段消息在切分前先查 24 小时 ledger 并按分段记子 key，支持 HTTP 429 `retry_after` 与网络抖动退避重试；新增 `send-video-file` 流式视频发送。
- **Ack 表情回执、进度草稿与热切换**：支持收到消息自动贴 `👀`、内置 `progress-draft.py` 可编辑进度清单、支持 `edited_message` 监听、`/activation always|mention` 会话级热切换及可选 `response_prefix`。
- **主动推送 API、耗时监控与多媒体闭环（v1.3.0）**：新增 `notify.py` 让 Muse 后台定时任务、长任务完成和异常告警可主动推送到 Telegram（支持静默时段、`critical` 穿透、去重和附带图文/视频）；新增 `metrics.py` 真实统计端到端 P50/P95 延迟（自动集成进 `doctor.sh`）；新增 `media-fetch.py` 标准化媒体拉取；将超 20 秒长任务与 `warm-wait` 彻底解耦；补齐 `/history` 及 `/new`/`/reset` 跨会话 `carryover_summary` 延续。
- **运维体检与秒级退回（v1.2.0）**：新增 `doctor.sh` 一键体检（退出码 `0/1/2`）、`prune-media.sh` 媒体缓存清理、`release-batch.sh` 显式退回队列（失败 5 秒内重试无需傻等超时）、首次启动防历史积压轰炸（`skip_backlog_on_first_run`）以及发送前连发合并提示。
- **通用插件扩展点**：`config.json` 提供默认关闭的 `hooks.on_record_script`，可异步将对话事件同步至 Hindsight、Notion、Obsidian 或自定义 Webhook，零外部依赖。

## 快速开始

1. **创建 Bot**：在 Telegram 找 `@BotFather` 执行 `/newbot` 获取 Token（多 Bot 协作群建议保持 `/setprivacy` 为 `Enabled`）。
2. **配置 Muse 连接器**：新建 `custom.telegram-bot`（`api.telegram.org`，将原始替代凭证直接放入 `/bot{}/` 路径段，勿对冒号做百分号编码），将 `custom-connectors/custom.telegram-bot/` 放入工作区并运行 `get-me` 测试。
3. **部署轮询与工具脚本**：将 `hooks/telegram-bridge.template.sh` 放到 `~/hooks/scripts/telegram-bridge.sh`，`telegram-bridge/bin/*` 放到 `~/workspace/telegram-bridge/bin/`，并从 `config.template.json` 生成 `config.json`（权限 `0600`），填入 `bot_username`；Hook 超时保持 `script_timeout_secs: 600`。
4. **注册命令菜单**：运行 `telegram_bot.py set-commands`。

## 注意事项

- **一个 Bot Token 只能给一个 Muse 轮询**：不要与另一个 Muse 或 OpenClaw 共用同一个 Bot Token。
- **审批边界**：业务工作流审批（`send-approval`）可直接在 Telegram 按钮完成；Meta Muse 平台级安全弹窗仍需在官方 Muse App/网页端确认。

## License

MIT — 见 [LICENSE](LICENSE)。
