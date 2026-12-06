# Gadget SDK 按需唤醒网关部署手册（Mode 2 · v3.0.5）

适用于已经在 Linux VPS（单机或多机，如 Oracle A1 + GCP）上完成 [facebookincubator/muse-gadget-sdk](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux) 配对的用户。

## 核心架构

- **唯一常驻进程**：每台托管 `musegadget@*.service` 的机器各自运行 1 个轻量的 `tg-muse-gateway.service`（纯 Python 3.10+ 标准库，零 `pip` 依赖）。
- **Muse 平时完全休眠**：所有 `musegadget@<account>.service` 均设为 `disabled` + `inactive`，空闲时对 Meta/Muse **零连接、零流量**。
- **按需唤醒 + 空闲自动休眠**：白名单用户在 Telegram 发消息（文字或 ≤2 MiB 图片）时自动 `systemctl start musegadget@<account>.service`，通过 `{"op": "muse_name"}` 确认就绪后转发消息；空闲 `idle_timeout_sec`（默认 600 秒）后自动 `systemctl stop`。
- **完整复用仓库核心能力**：自动加载 `telegram_bot.py` 的 **Markdown → Telegram HTML 渲染**与**代码块安全分段**（HTML 解析异常自动降级纯文本）、群聊 **0-唤醒 Ambient Buffer**（非 `@` 消息静默缓存，最多 30 条/24h，被 `@` 时自动附带上下文），以及可选的 `hooks.on_record_script`（如 `telegram-bridge/plugins/hindsight_sync.py`）。

---

## 1. 先停掉现有 `musegadget` 常驻服务并确认真实路径

在每台托管 Muse 实例的机器上执行：

```bash
# 查看本机实际运行的所有 musegadget 模板实例
systemctl list-units --type=service --all 'musegadget@*'

# 核对真实 socket 文件路径（注意大小写！）
ls -la /run/musegadget-*/musegadget.sock

# 取消开机自启并立即停止（改为由网关按需拉起）
sudo systemctl disable --now musegadget@<account1>.service musegadget@<account2>.service
```

> **防 409 冲突提醒**：如果之前在 Muse 云端 VM 里跑过旧的 VM 内桥接轮询且用的是同一个 Bot Token，记得先停掉旧轮询，避免两端同时 `getUpdates`。

---

## 2. 安装仓库与配置

```bash
sudo mkdir -p /opt/telegram-muse-bridge /etc/tg-muse-gateway /var/lib/tg-muse-gateway
# 将整个仓库放到 /opt/telegram-muse-bridge（保留目录结构以便自动复用 telegram_bot.py 与 plugins/）
sudo cp -r . /opt/telegram-muse-bridge/
sudo chmod 0755 /opt/telegram-muse-bridge/gadget-gateway/tg_muse_ondemand_gateway.py

sudo cp /opt/telegram-muse-bridge/gadget-gateway/config.template.json /etc/tg-muse-gateway/config.json
sudo chmod 0600 /etc/tg-muse-gateway/config.json
```

编辑 `/etc/tg-muse-gateway/config.json`：
- `allowed_user_ids`：填入你自己的 Telegram 数字 User ID（**必填**，Fail-Closed 安全门槛）。
- `accounts`：按本机实际托管的账号填入 `name`、`bot_token`、真实 `socket_path`（`/run/musegadget-<account>/musegadget.sock`，即使误填目录脚本也会自动补齐 `musegadget.sock`）和 `systemd_unit`（`musegadget@<account>.service`）。
- `hooks.on_record_script`（可选）：填 `/opt/telegram-muse-bridge/telegram-bridge/plugins/hindsight_sync.py` 即可启用 Hindsight 记忆同步。

---

## 3. 启动网关服务

```bash
sudo cp /opt/telegram-muse-bridge/gadget-gateway/tg-muse-gateway.service.template /etc/systemd/system/tg-muse-gateway.service
sudo systemctl daemon-reload
sudo systemctl enable --now tg-muse-gateway.service
sudo journalctl -u tg-muse-gateway.service -n 30 --no-pager
```

---

## 4. 四步验收

1. **初始全休眠**：`systemctl is-active 'musegadget@*.service'` 全部为 `inactive`。
2. **`/status` 不唤醒**：手机给 Bot 发 `/status`，秒回 `💤 已休眠`，服务仍保持 `inactive`。
3. **发消息按需唤醒**：发一句 `你好`（或带文字的图片），先显示 `⏳ 正在唤醒 ...`，随后收到 HTML 格式化的 Muse 回复；此时仅该账号实例变为 `active`，其余账号仍为 `inactive`。
4. **手动 & 自动休眠**：发 `/sleep` 立即变为 `inactive`；或正常聊完后静置 `idle_timeout_sec`（默认 600s），`journalctl` 中应出现 `Stopping musegadget@... (reason=idle 600s)`。

---

## 侧会话管理（v3.0.5 新增）

v3.0.2 修好了 `/new` 的 UUIDv5 问题，但每次 `/new` 都是一个全新侧会话，旧侧会话无法回到。v3.0.5 补上了完整闭环：

| 命令 | 作用 | 是否唤醒 Muse |
| :--- | :--- | :--- |
| `/sessions`（别名 `/chats` `/list`） | 列出本机账本里已有的侧会话（序号、名称、创建时间），并标出当前所在会话 | 否 |
| `/use <序号>`（别名 `/switch`） | 切回指定侧会话；`/use 0` 等价 `/main` | 否（下次发消息时才连） |
| `/rename <序号> <名称>` | 给侧会话起个人类可读的名字 | 否 |

实现要点：

- 会话偏好按 `chat_id:thread_id` 记账，存放于 `/var/lib/tg-muse-gateway/state.json` 的 `sessions` 段（与 `offsets` 同级，0600 权限），网关重启后自动回灌，不会因为重启丢会话。
- 会话记录包含 `mode`（main/side）、`epoch`（第几个侧会话）、`created`（创建时间戳）、`labels`（自定义名称）。
- **注意**：账本只覆盖本网关接管后创建/切换过的会话。Muse 官方 `service.py` 只认 `subscribe_chat` / `muse_name`，`muse_api.py` 只有 `/fetch_vms` 与 `/device_token/refresh`，**没有任何枚举历史会话的接口**，因此网关无法列出你在 Muse App 或旧桥里建的老旁聊——那些只能从 Muse 侧进入。

## 文件投递（v3.0.5）

Telegram 的 `document` / `audio` / `voice` / `video` / `video_note` / `animation` 现在会落到网关所在机器的本机磁盘，再把绝对路径交给 Muse。**不开公网端口、不走第三方图床、全程 Noise 加密隧道。**

链路：

1. 网关用 Bot API `getFile` 下载（单文件上限 20 MiB，这是 Telegram 的硬上限；可用 `inbox_max_bytes` 调低）；
2. 存到 `<inbox_dir>/<账号>/<下载时间戳>-<安全文件名>`，目录 0755、文件 0644，因为设备命令以 `MUSEGADGET_RUN_AS`（默认 `muse`）这个非特权账户执行；
3. 网关把「文件名 / 大小 / 类型 / 本机绝对路径」作为文字发给 Muse，并提示它用官方设备命令读取。

Muse 侧可用的原生命令（见 SDK `executor.py`）：

| 命令 | 能力 | 边界 |
| :--- | :--- | :--- |
| `file.read` | 按绝对路径读文件，返回 base64 | 每次最多 64 KiB，带 `offset`，用 `next_offset` 续读到 `eof` |
| `system.run` | 在本机 bash 执行 | 单流输出 96 KiB 截断，超时默认 120 s、最大 600 s |

补充行为：

- 图片如果是以「文件」形式发的（`document` + `image/*`）、且 ≤2 MiB，会走原有的图片通道直接投给 Muse，不落盘。
- `inbox` 按账号隔离，每账号一个子目录；`inbox_retention_sec`（默认 86400 s）到期自动删除，网关启动时和每次落盘后各清理一次。
- `muse` 账户只有读权限，写不进去；网关目录本身仍是 0700 root，不受影响。

> 注意：设备命令需要 Muse 端允许该设备执行命令。若 Muse 侧没有放行，`file.read` 会失败，此时把文件内容贴成文字或给公网链接仍是兜底方案。

## 多机部署说明（如 A1 + GCP）

`tg-muse-gateway` 直接调用本机 `systemctl` 管理本机 `musegadget@*.service`。账号分布在多台 VPS 时，**每台机器各部署一个 `tg-muse-gateway.service`**，各自配置本机负责的那几个账号即可，零跨机依赖。

## v3.0.5 实机加固说明

- **内置 `dynamic_credentials` 惰性垫片**：在 VPS 脱离 Muse 沙箱运行时自动注入只读占位模块，确保 `telegram_bot.py` 的 Markdown→HTML 渲染与代码块防劈断开箱生效，启动日志显式打印 `HTML renderer: enabled`。
- **`wake_timeout_sec` 默认 `180` 秒**（v3.0.5 由 90 提到）：SDK 遇云端 502 的退避阶梯是 2/4/8/16/32/60 秒，走完一轮约 122 秒；90 秒会在 60 秒那档重试前就判超时，180 秒可覆盖完整一轮。注意该值必须写在 `defaults` 段，放在顶层会被忽略。
- **`use_side_chat` 默认 `false`**：默认走 Muse 主对话，规避官方 `service.py` 在自定义 Side Chat 遇到后端 HTTP 400 时不自动重建的问题（仍可在 Telegram 内手动发 `/new` 切换 Side Chat）。
- **标准 UUIDv5 `session_id`（v3.0.5 根治 `/new` HTTP 400）**：`make_session_id()` 改为生成确定性 RFC 4122 UUIDv5，满足 Muse 后端 UUID 校验，`/new` 触发后端返回 404 后由官方 `service.py` 自动创建全新 Side Chat。
