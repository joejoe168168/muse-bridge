# Telegram Muse Bridge Plus (v2.0.0)

> [English](README.md) | **简体中文** | [架构、部署、故障恢复与回滚手册](docs/ARCHITECTURE_AND_OPS.md)

**稳定、低 Token 消耗、支持多媒体与多 Bot 群聊的 Meta Muse ↔ Telegram 远程控制系统**——免公网服务器、免 Webhook、统一状态机 + 死信队列、三路零 Token 路由、持续 Typing 与审批卡死提醒、防篡改审批库。

[![CI](https://github.com/z1010223zero-pixel/telegram-muse-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/z1010223zero-pixel/telegram-muse-bridge/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)

## 一句话让 Muse 自动部署

把下面这句话直接发给你的 Meta Muse：

```text
帮我用 https://github.com/z1010223zero-pixel/telegram-muse-bridge 把 Telegram 接入你，按仓库根目录的 AGENTS.md 自动完成部署。
```

Muse 会自动读取 [`AGENTS.md`](AGENTS.md) 完成脚本安装、权限配置与自检；你只需在 `@BotFather` 创建 Bot 并将 Token 填入 Muse 安全连接器卡片。

## v2.0.0 核心升级亮点

- **路由、审批存储与卡死看门狗（v2.0.0）**：新增 `router.py` 把每条 Telegram 消息路由到正确的 Muse 会话，`approval-store.py` 持久化聊天内审批请求，`queue_store.py` 支撑落盘消息队列，`stuck_watchdog.py` 检测并恢复卡住的批次，`typing_keeper.py` 在 LLM agent 长任务期间保持 typing 状态。让这个 Telegram bot bridge for Muse 成为常驻的 AI assistant / LLM agent 聊天机器人，带 automation 钩子。
- **统一可靠状态机（`queue_store.py`）**：`RECEIVED → PENDING → PROCESSING → DONE`，失败自动指数退避 `RETRY`，超限转入 `dead_letter.jsonl` 留存排查；全链路 `flock` + `os.fsync()` + 唯一 `event_id` + `.watch.lock` 单消费者防 409 冲突。
- **发送防重复与 `UNKNOWN` 态（`telegram_bot.py`）**：24 小时多段幂等账本区分 `SENT / FAILED / UNKNOWN`（超时记为 `UNKNOWN` 拒绝盲目重发）；支持 HTTP 429 自动退避、Markdown→HTML 与代码块感知防劈断、`send-video-file`、`send-quote`（`<blockquote>`）和 `is-group-admin`。
- **零 Token 三路路由（`router.py`）**：显式 `DROP / AMBIENT / WAKE` 路由，默认开启 Fail-Closed 用户与群白名单（未授权记入 `unknown_senders.json`），按 `bot_id + chat_id + thread_id` 隔离 Ambient Buffer（默认 30 条 / 24h 时间窗），100 条无关群消息 0 唤醒。
- **零 Token 体验伴侣**：`typing_keeper.py`（4 秒持续 `typing...`，支持 Forum Topic）、`stuck_watchdog.py`（超 180 秒自动发一条幂等提醒，解决卡在 Muse 客户端系统审批弹窗的干等痛点）与 `progress-draft.py` 可编辑进度卡。
- **多媒体安全加固与防篡改审批库**：`media-fetch.py` 下载前校验 `file_size`、严格 MIME/扩展名白名单与路径消毒；`approval-store.py` 实现 30 分钟强过期、严格鉴权与 SHA-256 `payload_hash` 参数防篡改绑定。
- **主动推送、延迟监控与运维闭环**：`notify.py` 主动推送（分级、静默时段、`critical` 穿透）、`metrics.py` P50/P95 延迟统计、`doctor.sh` 一键体检、`prune-media.sh`、`HATCH_HOOK_DRY_RUN=1` 只读干跑、`bridge.stop` 维护开关、`transcript.md` 隔离记录与 `hooks.on_record_script` 可选插件（内置 `hindsight_sync.py`）。

完整架构、部署备份、24 项自动化测试、故障恢复与一键回滚步骤请查看 [`docs/ARCHITECTURE_AND_OPS.md`](docs/ARCHITECTURE_AND_OPS.md)。

## License

MIT — 见 [LICENSE](LICENSE)。
