# Telegram 机器人使用指南

最后更新:2026-07-24

面向终端用户(交易员 / 管理员),介绍 Telegram Bot 的配置、添加、绑定、指令用法、多步引导、查询示例、通知接收与故障排查。Bot 能力与飞书机器人对等,基于 Telegram Bot API 收发消息,回复采用 Markdown 格式;多步引导首步提供 InlineKeyboard 快捷按钮。回复语言跟随用户设置(中文 `zh` / 英文 `en`),默认中文。

---

## 1. Bot 创建与配置

Telegram Bot 凭证已由管理员在后台 KeyStore(管理员后台 → Admin 配置页面)中统一配置并加密存储,普通用户无需手动修改 `.env` 或代码。已配置的信息如下:

| 配置项 | 值 / 说明 |
|---|---|
| Bot Token | `8853013723:AAH0zdyrI3C2yH4mYAQOtOW-0pUzUVnTK4w`(已配置在 KeyStore 中,加密存储,日志中仅显示末 4 位) |
| 默认 Chat ID(User ID) | `8664982803`(关键告警 @ 提及的用户、私聊通知投递目标) |
| 默认 Group ID | `-1003945437390`(群组消息广播目标,群组 chat_id 为负数) |
| Bot 地址 | [t.me/autoaAI_bot](https://t.me/autoaAI_bot) |

**KeyStore 字段映射**(管理员在 Admin 配置页面填写,系统自动写回运行期配置):

| KeyStore 分类.字段 | 运行期配置项 | 说明 |
|---|---|---|
| `telegram.bot_token` | `telegram_bot_token` | Bot Token,留空则 Bot 不可用(所有发送 / 接收方法降级跳过,不 mock) |
| `telegram.user_id` | `telegram_chat_id` | 默认接收用户 chat_id,@ 提及与无偏好地址时通知回退到此 |
| `telegram.group_id` | `telegram_group_id` | 默认接收群组 chat_id,群广播目标 |

**其他运行期配置**(由管理员在配置中维护):

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `telegram_enabled` | `True` | Bot 总开关,关闭后所有发送 / 接收方法返回 False / 空 |
| `telegram_webhook_url` | 空 | Webhook 回调公网地址;配置后走 Webhook 接收模式 |
| `telegram_secret_token` | 空 | 可选,校验请求头 `X-Telegram-Bot-Api-Secret-Token`,防伪造回调 |
| `telegram_poll_mode` | `False` | 长轮询模式开关;无 Webhook 时改为 `True` 走长轮询接收 |

配置变更请通过管理员后台 KeyStore 页面操作,无需手动编辑配置文件。凭证缺失时 Bot 自动降级:所有发送 / 接收方法返回 False / 空,绝不 mock 假发送,日志中 Bot Token 始终脱敏(仅显示末 4 位)。

---

## 2. Bot 添加方式

- **私聊**:在 Telegram 中搜索 [@autoaAI_bot](https://t.me/autoaAI_bot),打开对话后点击 **Start** 开始。私聊中发送指令,Bot 通过 `sendMessage` 回复 Markdown 文本或 InlineKeyboard。
- **添加到群**:进入群设置 →「添加成员」→ 搜索 @autoaAI_bot 添加。Bot 会自动识别群组命令带 `@botname` 后缀的形式(如 `/menu@autoaAI_bot`),并剥离后缀后路由,无需用户手动处理。
- 添加到群后,需确认 Bot 在群中有 **发送消息权限**,否则指令回复与通知投递会失败。

> 仅支持文本指令。发送非文本消息(图片 / 文件 / 贴纸等)时,Bot 回复:`仅支持文本指令。/ Text commands only.`

---

## 3. 绑定租户

首次使用需将 Telegram 会话(`chat_id`)与系统用户 / 租户绑定,绑定后 Bot 才能查询该租户的交易员 / 持仓 / 盈亏数据。绑定使用 **JWT 访问令牌(access token)**,非租户 slug。在对话中发送:

```
/bind <access_token>
```

示例:

```
/bind eyJhbGciOiJIUzI1NiJ9.payload.signature
```

- `<access_token>` 为用户在 Web 控制台获取的访问令牌(JWT),登录后于个人设置或令牌页面复制。
- 中文「绑定 `<access_token>`」或英文 `bind <access_token>` 同样可用。
- Bot 校验令牌有效且类型为 access token 后,解出 `sub`(user_id)与 `tid`(tenant_id),建立 `chat_id ↔ tenant_id / user_id` 绑定并回复:`✅ 绑定成功!发送「菜单」开始使用。`
- 未绑定账号时,除绑定指令外的其他指令一律返回 `⚠️ 未绑定账号` 提示(越权保护)。
- 绑定记录持久化于 `telegram_bindings` 表(`chat_id` 唯一,重复绑定即更新);查询走 Redis 缓存(key:`telegram:binding:{chat_id}`,TTL 1 小时),未命中回查数据库,旁路 RLS 直查。
- 也可通过系统内 API 主动绑定:
  - `POST /api/v1/telegram/bind`(需 access token,任意非 viewer 角色:tenant_admin / trader / risk),请求体 `{"chat_id": "<chat_id>"}`。
  - `POST /api/v1/telegram/unbind`(同上鉴权)解除绑定。
- 绑定错误提示:
  - `❌ token 无效或已过期` —— 令牌非法或过期,重新登录获取。
  - `❌ 请使用 access token 绑定` —— 误用了 refresh token 等,需用 access token。
  - `❌ token 缺少必要字段` / `❌ token 字段非法` —— 令牌内容异常,重新获取。

---

## 4. 指令菜单

发送 `/menu`(或 `/start` / `/help` / `菜单` / `帮助` / `help` / `?`)可随时打开主菜单。Bot 支持的完整指令如下,指令词支持中英文与斜杠命令(群组中可带 `@autoaAI_bot` 后缀):

### 4.1 入口与查询类

| 指令 | 说明 | 示例 |
|---|---|---|
| `/start` | 启动机器人(无参数时返回主菜单) | `/start` |
| `/menu` | 显示主菜单(Markdown 文本) | `/menu` |
| `/bind <access_token>` | 绑定账号 | `/bind eyJhbGciOi...` |
| `/positions` | 查询当前开仓持仓 | `/positions` |
| `/pnl` | 查询盈亏汇总(按交易员聚合) | `/pnl` |
| `/decisions <id>` | 查询交易员最近 10 条 AI 决策日志 | `/decisions 550e8400-e29b-41d4-a716-446655440000` |
| `/status` | 查询系统状态(跨租户聚合) | `/status` |
| `/risk` | 查询租户级风控配置(可加 `<id>` 查交易员级) | `/risk` |
| `/language <zh\|en>` | 切换通知语言(可简写 `/lang`) | `/language en` |

### 4.2 生命周期与管理类

| 指令 | 说明 | 示例 |
|---|---|---|
| `/new` | 创建交易员(多步引导,首步 InlineKeyboard) | `/new` |
| `/start <id>` | 启动指定交易员 | `/start 550e8400-...` |
| `/stop <id>` | 停止指定交易员(不平仓) | `/stop 550e8400-...` |
| `/pause <id>` | 暂停指定交易员 | `/pause 550e8400-...` |
| `/resume <id>` | 恢复指定交易员 | `/resume 550e8400-...` |
| `/delete <id>` | 删除指定交易员(须先停止) | `/delete 550e8400-...` |
| `/strategy <id> <策略>` | 修改交易员策略插件 | `/strategy 550e8400-... grid_strategy` |
| `/model <id> <模型>` | 切换交易员 AI 模型(输入 `none` 清空) | `/model 550e8400-... deepseek-v4-flash` |

### 4.3 风控修改类

| 指令 | 说明 | 示例 |
|---|---|---|
| `/risk <id> <key> <value>` | 修改交易员级风控配置项(数值自动转数字) | `/risk 550e8400-... max_position 5` |
| `/risk tenant <key> <value>` | 修改租户级风控配置项 | `/risk tenant max_drawdown 0.15` |

> **关于 `/start`**:`/start`(无参数)返回主菜单;`/start <id>`(带交易员 ID)启动指定交易员。两者靠是否带参数区分。
>
> **关于 `<id>`**:交易员相关指令中的 `<id>` 为交易员 UUID,在创建成功消息中返回(形如 `ID: 550e8400-...`),也可在「持仓」消息或 Web 控制台中查看,复制后粘贴使用即可。
>
> **中文指令同样可用**,与飞书一致(如 `持仓` / `盈亏` / `状态` / `风控` / `决策 <id>` / `启停 <id>` / `修改策略 <id> <策略>` / `切换模型 <id> <模型>` / `语言 en` 等)。
>
> **自然语言兜底**:未精确匹配指令时,Bot 复用飞书关键词模糊匹配。如发送「建个交易员」会引导你发送规范入口指令;「持仓情况」「仓位」会提示发送「持仓」;「运行情况」「系统」会提示发送「状态」。参数类指令不做模糊匹配,避免误操作。

---

## 5. 多步引导创建交易员

发送 `/new`(或 `/create` / `新增交易员` / `create trader` / `新建交易员` / `添加交易员`)进入引导流程。Bot 分步采集以下信息,每步校验输入,全部完成后自动调用 `TraderEngine.create_trader` 创建交易员并返回其名称与 ID。

- 会话状态持久化于 Redis(key:`telegram:session:{chat_id}`,TTL **10 分钟**),期间无输入自动取消回 IDLE。
- 任意一步发送「取消」/ `cancel` / `退出` / `exit` 可立即退出流程。
- **首步(交易所)提供 InlineKeyboard 快捷按钮**,可点选也可手动输入;其余步骤为文本输入。
- 输入无效时 Bot 会提示原因并要求重新输入当前步骤。

| 步骤 | 采集项 | 可选值 / 格式 |
|---|---|---|
| 1 | 交易所 | `binance` / `okx` / `bybit` / `gate` / `bitget` / `deribit`(首步提供 InlineKeyboard 按钮点选) |
| 2 | 交易类型 | `spot`(现货)/ `futures`(合约)/ `options`(期权) |
| 3 | 币种 | 含 `/` 的交易对,如 `BTC/USDT` |
| 4 | 分配资金 | USD,正数,如 `1000` |
| 5 | 策略插件 | `grid_strategy` / `dca_strategy` / `trend_strategy` / `arbitrage_strategy` |
| 6 | AI 模型 | 如 `deepseek-v4-flash`;输入 `skip` / `无` / `none` 跳过 AI 引擎(不绑定 trading_agents) |
| 7 | 风险等级 | `low` / `medium` / `high` / `aggressive` |

> **InlineKeyboard 回调**:首步交易所按钮的 `callback_data` 编码为 `sess:exchange:<值>`(如 `sess:exchange:okx`),Bot 校验点选值合法后推进下一步。会话中发送非当前步骤的即时指令会被当作步骤输入处理,如需执行其他指令请先发送「取消」退出流程。

创建成功后回复示例:

```
✅ 交易员已创建:
名称:trader-BTC/USDT-grid_strategy
ID:550e8400-e29b-41d4-a716-446655440000
交易所:okx
币种:BTC/USDT
策略:grid_strategy
```

> 交易员名称自动生成为 `trader-<币种>-<策略>`。后续「/start / /pause / /delete / /strategy / /model / /decisions」等指令需使用返回的 ID。

---

## 6. 面板查询指令示例

查询指令返回 Markdown 文本。**注意**:Telegram MarkdownV1 **不支持渲染表格**(与飞书卡片不同),因此 Bot 用代码块 / 列表形式呈现数据,而非 Markdown 表格。以下为各指令的实际返回格式。

### 6.1 持仓(发送 `/positions` 或「持仓」)

标题:`*📊 持仓(N)*`,正文为按持仓逐条展示的代码块:

```
📊 持仓(2)

*trader-BTC/USDT-grid* · BTC/USDT 👻
  方向: `long` | 数量: `0.5`
  开仓价: `60000` | 标记价: `61500`
  未实现盈亏: `750` | 杠杆: `5x`
*trader-ETH/USDT-dca* · ETH/USDT
  方向: `short` | 数量: `10`
  开仓价: `3000` | 标记价: `2950`
  未实现盈亏: `500` | 杠杆: `3x`

_幽灵 👻 = 策略逻辑持仓但交易所未实际成交。_
```

> `👻` 标记表示幽灵持仓(策略逻辑持仓但交易所未实际成交)。无开仓持仓时显示 `_暂无开仓持仓。_`。

### 6.2 盈亏(发送 `/pnl` 或「盈亏」)

标题:`*💰 盈亏汇总*`,正文为汇总行 + 按交易员聚合列表:

```
💰 盈亏汇总

*总未实现:* `1250` | *总已实现:* `3200`

*trader-BTC/USDT-grid* — 未实现: `750` | 已实现: `1200`
*trader-ETH/USDT-dca* — 未实现: `500` | 已实现: `2000`

_盈亏由本地持仓汇总。_
```

### 6.3 决策日志(发送 `/decisions <id>` 或「决策 <id>」)

标题:`*🧾 决策日志 · <交易员名>(N)*`,正文为编号列表,每条含时间 / 动作 / 币种 / 方向 / 数量 / 价格 / 置信度 / 模型 / 原因:

```
🧾 决策日志 · trader-BTC/USDT-grid(2)

1. `[2026-07-24 10:30:15]` *open BTC/USDT*
   方向: `long` | 数量: `0.5` | 价格: `60000` | 置信度: `0.82`
   模型: `deepseek-v4-flash`
   原因:突破前高,成交量放大
2. `[2026-07-24 09:15:00]` *close ETH/USDT*
   方向: `short` | 数量: `10` | 价格: `2950` | 置信度: `0.75`
   模型: `deepseek-v4-flash`
   原因:达到止盈目标
```

> 缺少 `<id>` 时提示「请提供交易员 ID」;无决策日志时显示 `_暂无决策日志。_`。

### 6.4 系统状态(发送 `/status` 或「状态」)

标题:`*💚 系统状态*`,正文为指标快照(跨租户聚合,旁路 RLS):

```
💚 系统状态

*交易员:* 运行中 3 / 共 5
*开仓持仓:* 8
*LLM 调用:* `1240` | *Token 用量:* `568000`
*飞书应用:* ✅ | *群 Webhook:* ✅
*Telegram Bot:* ✅

_状态来自运行期指标快照。_
```

> `Telegram Bot` 行展示当前 Bot 是否可用(token 已配置且总开关开启)。LLM 指标来自运行期 metrics 快照。

### 6.5 风控配置(发送 `/risk` 或「风控 <id>」)

标题:`*🛡 风控配置 · tenant*`(或 `· trader`),正文含范围 / 状态 / 配置项列表:

```
🛡 风控配置 · tenant

*范围:* tenant
*状态:* ✅ 启用

- `max_position`: `5`
- `max_drawdown`: `0.15`
- `cooldown_sec`: `300`

_修改:风控 <key> <value>_
```

> 修改配置项(`风控 <id> <key> <value>` / `风控 tenant <key> <value>`)复用飞书 handler,修改成功后回复:`✅ 风控配置已更新:<key> = <value>`。未设置风控配置时显示 `_未设置风控配置(使用默认)。_`。

---

## 7. 通知接收

Bot 通过 `TelegramNotifier`(`notifications/notifiers/telegram.py`)自动向绑定的私聊 / 群组推送告警通知,格式为 Markdown(`*{title}*\n\n{text}`)。

**投递目标优先级**:
1. 用户偏好地址(`address`,即绑定的 chat_id)。
2. 为空时回退到全局 `telegram_chat_id`(默认 User ID `8664982803`)。

**群组消息**统一投递到已配置的群(Group ID `-1003945437390`)。

通知类型与触发场景(与飞书机器人对等):

### 7.1 交易类通知

| 通知类型 | 触发场景 | 含字段 |
|---|---|---|
| 开仓 | 交易员新建仓位 | 时间 / 交易员 / 交易所 / 交易类型 / 币种 / 方向 / 数量 / 价格 / 仓位占比 / 止盈 / 止损 / 理由 |
| 平仓 | 交易员关闭仓位 | 时间 / 交易员 / 交易所 / 交易类型 / 币种 / 方向 / 数量 / 平仓价格 / 已实现盈亏 / 平仓理由 |
| 止盈触发 | 止盈条件命中并执行 | 时间 / 交易员 / 交易所 / 币种 / 方向 / 数量 / 止盈价 / 成交价 / 已实现盈亏 / 仓位占比 / 理由 |
| 止损触发 | 止损条件命中并执行(含亏损阈值触发) | 时间 / 交易员 / 交易所 / 币种 / 方向 / 数量 / 止损价 / 成交价 / 未实现盈亏 / 亏损比例 / 理由 |

### 7.2 风控类通知

| 通知类型 | 触发场景 | 含字段 |
|---|---|---|
| 风控熔断 | 风控引擎触发熔断(最大回撤 / 单仓亏损超限 / 拒单等) | 时间 / 租户 / 触发原因 / 冷却时间 / 当前回撤 / 回撤阈值 / 影响范围(租户停止新开仓) |
| 保证金告警 | 保证金率过低 | 时间 / 交易所 / 币种 / 方向 / 当前保证金率 / 保证金占用 / 持仓名义价值 |
| 强平预警 | 临近强平 | 时间 / 交易所 / 币种 / 方向 / 标记价 / 强平价 / 距离强平百分比 |

### 7.3 其他通知

| 通知类型 | 触发场景 | 含字段 |
|---|---|---|
| 幽灵持仓检测 | 策略逻辑持仓与交易所实际成交不一致(未同步 / 不匹配 / 已接管) | 时间 / 交易所 / 币种 / 方向 / 数量 / 开仓价 / 差异类型 / 是否已接管 / 是否补挂条件单 |
| 异常自愈 | 系统自动恢复异常 | 时间 / 组件 / 异常类型 / 异常原因 / 恢复动作 / 是否恢复成功 |
| Alertmanager 告警 | Prometheus / Alertmanager 推送的监控告警(含 Key 缺口等基础设施告警) | 告警状态 / 严重度 / 告警名 / 租户 / 摘要 / 详情 |

**@ 提及功能**:关键告警(风控熔断 / 强平预警 / 系统异常等)会 @ 提及已配置的用户(默认 User ID `8664982803`),确保第一时间被看到。Bot Token 未配置时通知跳过并日志告警,不 mock 假发送。

---

## 8. 故障排查

| 现象 | 可能原因 | 处理建议 |
|---|---|---|
| Bot 无响应 | 未绑定账号 / Bot Token 未配置或总开关关闭 / 未正确添加 Bot | 先发送 `/bind <access_token>`;联系管理员检查 KeyStore 中 Bot Token 与 `telegram_enabled` |
| 提示「⚠️ 未绑定账号」 | Telegram 会话未与系统用户关联 | 发送 `/bind <access_token>` 完成绑定(access token 为 JWT,非租户 slug) |
| Webhook 失败 / 收不到消息 | Webhook 地址不可达 / 未配置 / 被防火墙拦截 | 改用长轮询模式:管理员设置 `telegram_poll_mode=true` 并调用 `POST /api/v1/telegram/poll/start`(需租户管理员鉴权),系统会先删除已有 Webhook 再启动轮询 |
| 长轮询未运行 | 未启动或已停止 | 调用 `POST /api/v1/telegram/poll/start` 启动、`/poll/stop` 停止、`GET /api/v1/telegram/poll/status` 查询状态(均需鉴权) |
| 提示「请提供交易员 ID」 | 命令缺少交易员 UUID | 在创建成功消息或「/positions」消息中复制交易员 ID 后重试 |
| 提示「❌ 交易员不存在」 | ID 错误或交易员属于其他租户 | 核对 ID;确认交易员属于当前绑定租户(RLS 隔离) |
| 提示「❌ ID 格式无效」 | 风控等命令的 ID 不是合法 UUID | 复制完整 UUID(含连字符,形如 `550e8400-e29b-41d4-a716-446655440000`)后重试 |
| 操作返回「❌ 操作失败」 | 交易员状态不允许该操作(如未停止即删除) | 按提示先 `/stop` / `/pause` 交易员再操作 |
| `/start <id>` 不启动交易员 | 与「返回菜单」的 `/start` 混淆 | 确认带上了交易员 ID 参数;`/start`(无参数)只会返回菜单 |
| 权限不足 / 群内无回复 | Bot 在群中无发送消息权限 | 群设置中确认 Bot 有发送消息权限;提升 Bot 为群管理员或调整权限 |
| 命令不识别 | 命令拼写错误或参数缺失 | 发送 `/menu` 查看可用命令与用法;群组中可带 `@autoaAI_bot` 后缀 |
| 创建交易员失败 | 交易所 / 策略名 / 资金等输入无效 | 按引导提示的可选值重新输入;发送「取消」后重新开始 |
| 查询无数据 | 未创建交易员或交易员未启动 | 先 `/new` 创建,创建后 `/start <id>` 开始运行 |
| 会话中途失效 | 引导流程超过 10 分钟无输入 | 重新发送 `/new` 开始;会话状态在 Redis 中 TTL 10 分钟 |
| 通知未收到 | chat_id 未绑定 / Bot Token 未配置 / Bot 无群发送权限 | 确认账号已绑定;联系管理员检查 Bot Token 与 Bot 群权限 |
| 绑定失败 | access token 无效 / 已过期 / 类型错误 | 重新登录 Web 控制台获取新的 access token;确认使用 access token 而非 refresh token |
| Markdown 显示异常 | 部分特殊字符未转义 / 客户端版本差异 | 以 Bot 返回文本为准;如持续异常可联系管理员 |

---

## 注意事项

- **绑定方式**:绑定使用 `/bind <access_token>`(JWT 访问令牌),非租户 slug。令牌从 Web 控制台获取,绑定后 `chat_id` 与租户 / 用户一一对应。
- **接收模式**:Bot 支持 Webhook 与长轮询两种接收模式。Webhook 模式由 Telegram 服务器主动回调 `POST /api/v1/telegram/webhook`(可选校验 `X-Telegram-Bot-Api-Secret-Token` 头);长轮询模式由后端通过 `getUpdates` 主动拉取 Update。无公网回调地址时改用长轮询(`telegram_poll_mode=true`)。
- **Markdown 限制**:Telegram MarkdownV1 支持粗体 `*text*`、斜体 `_text_`、代码 `` `code` ``、预格式化 ``` ```block``` ```、链接 `[text](url)`,**不支持表格**(飞书卡片支持),故查询结果用代码块 / 列表呈现,非 Markdown 表格。
- **语言切换**:发送 `/language zh` 或 `/language en` 切换通知语言,设置持久化到 `users.language`,影响后续所有指令回复与通知文案。
- **会话隔离**:每个 `chat_id` 同时只有一个活跃会话;引导流程中发送非当前步骤的即时指令会被当作步骤输入处理,如需执行其他指令请先发送「取消」退出流程。
- **权限隔离**:指令路由基于 RLS(行级安全)隔离租户,只能查询 / 操作当前绑定租户的数据;`/status` 指令为跨租户聚合(旁路 RLS)展示全局指标。
- **凭证安全**:Bot Token 加密存储于 KeyStore,不在文档 / 日志 / 前端暴露(日志仅显示末 4 位);管理员通过后台界面管理,无需手动编辑配置文件。
