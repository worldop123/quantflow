# P0-C5/C6/C10:密钥轮换运维手册

**适用场景**:JWT 签名密钥(`SECRET_KEY`)与 KMS 主加密密钥(`MASTER_ENCRYPTION_KEY`)的轮换。
**最后更新**:2026-07-26
**关联脚本**:[backend/scripts/generate_secrets.py](file:///c:/Users/xloin/Music/cc/backend/scripts/generate_secrets.py)、[backend/scripts/migrate_master_key.py](file:///c:/Users/xloin/Music/cc/backend/scripts/migrate_master_key.py)

---

## 1. 何时需要轮换

| 触发条件 | 轮换项 | 紧急度 |
|----------|--------|--------|
| `.env` 泄露到公网 / Git / 聊天工具 | SECRET_KEY + MASTER_ENCRYPTION_KEY + 全部第三方 Key | 立即 |
| 离职 / 权限变更后密钥可能被知悉 | SECRET_KEY + MASTER_ENCRYPTION_KEY | 本周 |
| 定期安全加固(每 6 个月) | MASTER_ENCRYPTION_KEY | 计划 |
| 生产环境从开发密钥迁移(本次 P0-C5/C6) | SECRET_KEY + MASTER_ENCRYPTION_KEY | 已完成 2026-07-26 |

> **密钥分离原则**:`SECRET_KEY`(JWT 签名)与 `MASTER_ENCRYPTION_KEY`(Fernet 加密)必须独立,
> 互不派生。一个泄露不应导致另一个失守。生产环境 `MASTER_ENCRYPTION_KEY` 留空时,
> [common/config.py](file:///c:/Users/xloin/Music/cc/backend/common/config.py) 的 `_validate_master_encryption_key` 会拒绝启动。

---

## 2. 轮换前置条件

1. **确认旧密钥可解密现有数据**——否则迁移会失败:
   ```bash
   # 旧 MASTER_ENCRYPTION_KEY 为空时,从旧 SECRET_KEY 派生:
   docker exec cc-backend /app/.venv/bin/python -c "
   import hashlib, base64
   old_secret = '<旧SECRET_KEY>'
   print(base64.urlsafe_b64encode(hashlib.sha256(old_secret.encode()).digest()).decode())
   "
   # 用该派生 key 验证可解密 api_keys(见下方验证脚本)
   ```
2. **通知用户**:轮换 `SECRET_KEY` 后所有 JWT 立即失效,在线用户需重新登录。
3. **选择低峰窗口**:DB + Redis 迁移本身 < 2 秒,但容器重建 + 健康检查约 30 秒,
   期间交易引擎短暂不可用。

---

## 3. 轮换步骤(完整流程)

### 步骤 1:生成新强密钥

```bash
# 在 backend 容器内用 venv python 运行(保证 cryptography 可用)
docker exec cc-backend /app/.venv/bin/python /app/scripts/generate_secrets.py
# 输出示例:
#   SECRET_KEY=<64 字节 hex>
#   MASTER_ENCRYPTION_KEY=<Fernet urlsafe base64>
```

> 也可加 `--write` 直接写入 `backend/.env`(自动备份到 `.env.bak.{timestamp}`)。
> **注意**:`--write` 只更新 `backend/.env`,需同步更新根 `.env`(docker-compose 变量插值源)。

### 步骤 2:写入 .env(两个文件都要改)

需同时更新 **根 `.env`** 与 **`backend/.env`**:
- 根 `.env`:docker-compose 用 `${SECRET_KEY}` / `${MASTER_ENCRYPTION_KEY}` 插值注入容器环境变量;
- `backend/.env`:pydantic-settings 直接读取(容器 working_dir=/app)。

> 环境变量优先级 > .env 文件。若只改 `backend/.env` 不改根 `.env`,
> `docker compose up -d` 重建容器时仍会注入旧值覆盖。

### 步骤 3:迁移已加密数据(关键,不可跳过)

```bash
# 旧 MASTER_ENCRYPTION_KEY 为空时,--old-key 传从旧 SECRET_KEY 派生的 Fernet key(步骤 1 计算)
# 新密钥从当前 .env 读取(需已写入但容器未重建)
docker exec \
  -e SECRET_KEY=<新SECRET_KEY> \
  -e MASTER_ENCRYPTION_KEY=<新MASTER_ENCRYPTION_KEY> \
  cc-backend /app/.venv/bin/python /app/scripts/migrate_master_key.py \
  --old-key "<旧Fernet密钥>"
```

迁移内容:
- DB:`api_keys`(encrypted_key/secret/passphrase)、`user_configs.model_config`、`notification_preferences.channels_config`
- Redis:`keystore:entries` HASH(84 个 KeyEntry,含 exchange/cn_model/global_model 等类别)

**`--redis-only`**:若 DB 已迁移成功但 Redis 失败,可单独补跑 Redis:
```bash
docker exec -e MASTER_ENCRYPTION_KEY=<新> cc-backend /app/.venv/bin/python \
  /app/scripts/migrate_master_key.py --old-key "<旧>" --redis-only
```

### 步骤 4:重建后端容器(加载新环境变量)

```bash
# ⚠️ 不能用 docker compose restart —— 它保留旧容器配置(旧 env vars)
# 必须用 docker compose up -d 触发容器重建以读取新 .env 插值
docker compose up -d backend
```

### 步骤 5:验证

```bash
# 1. 容器健康
docker ps --filter "name=cc-backend" --format "{{.Status}}"  # 应显示 healthy

# 2. 新密钥已加载
docker exec cc-backend /app/.venv/bin/python -c "
import os
print('SECRET=' + os.environ['SECRET_KEY'][:16] + '...')
print('MASTER=' + os.environ['MASTER_ENCRYPTION_KEY'][:16] + '...')
"

# 3. 解密验证(DB api_keys + Redis KeyStore 均可用新密钥解密)
docker exec cc-backend /app/.venv/bin/python -c "
import asyncio, json, sys
sys.path.insert(0, '/app')
async def v():
    from sqlalchemy import select
    from common.db import AsyncSessionLocal
    from common.models import ApiKey
    from common.redis_client import get_redis
    from saas.kms import _fernet
    async with AsyncSessionLocal() as s:
        rows = (await s.execute(select(ApiKey))).scalars().all()
        ok = sum(1 for r in rows for c in ('encrypted_key','encrypted_secret','encrypted_passphrase')
                 if (getattr(r,c) or '').startswith('gAAAAA') and _fernet.decrypt(getattr(r,c).encode()))
    redis = get_redis()
    fields = await redis.hgetall('keystore:entries')
    rok = sum(1 for f,raw in fields.items()
              if json.loads(raw.decode() if isinstance(raw,bytes) else raw).get('encrypted_value','').startswith('gAAAAA'))
    print(f'DB ok={ok} Redis encrypted={rok}')
asyncio.run(v())
"
```

---

## 4. 回滚(迁移失败时)

若迁移失败(DB 事务回滚,数据仍是旧密钥):

1. **不要重建容器**——保持后端用旧密钥运行;
2. 还原 `.env` 到旧值(从 `.env.bak.{timestamp}` 备份恢复);
3. 排查迁移失败原因(看 stderr 输出),修复后重试。

若迁移成功但重建后解密失败(罕见,通常是 .env 两个文件不同步):

1. 还原 `.env` 两个文件到旧值;
2. 用旧密钥重新迁移(反向:`--old-key <新密钥>`,新密钥=旧密钥)——将数据加密回旧密钥;
3. `docker compose up -d backend` 重建回旧密钥状态。

---

## 5. 第三方 Key 轮换(C10 扩展)

`.env` 中的第三方 Key(DeepSeek / 飞书 / Telegram / SMTP / 交易所数据源等)泄露后,
**代码层无法轮换,必须到各服务后台吊销 + 重新签发**:

| 服务 | 轮换地址 | .env 变量 |
|------|----------|-----------|
| DeepSeek | https://platform.deepseek.com/api_keys | `DEEPSEEK_API_KEY` |
| 飞书 | https://open.feishu.cn/app | `FEISHU_APP_SECRET` |
| Telegram | @BotFather → /revoke | `TELEGRAM_BOT_TOKEN` |
| 163 SMTP | https://mail.163.com → 客户端授权密码 | `SMTP_PASSWORD` |
| Etherscan | https://etherscan.io/myapikey | `ETHERSCAN_API_KEY` |

轮换后更新 `.env` + `docker compose up -d backend` 重建容器即可,无需运行迁移脚本
(第三方 Key 不经 Fernet 加密,直接以明文环境变量被服务读取)。

> **长期方案**:真实凭证应迁入 docker secrets / HashiCorp Vault,`.env` 仅保留占位符。
> 本次 P0 优先解决 SECRET_KEY / MASTER_ENCRYPTION_KEY 弱密钥问题,第三方 Key 明文存储
> 列为 P1 跟踪(见 [security-audit-2026-07-26.md](file:///c:/Users/xloin/Music/cc/docs/security-audit-2026-07-26.md) C10)。

---

## 6. 历史记录

| 日期 | 操作 | 旧密钥指纹 | 新密钥指纹 | 迁移行数 |
|------|------|-----------|-----------|---------|
| 2026-07-26 | 首次:弱占位符 → 强随机密钥 | `grzmbMskNBi_Q5K_...`(派生) | `BNTbHvxh2HPEAynB...` | DB 9 + Redis 18 |
