"""轻量幂等迁移:对存量库补齐 ORM 新增列,避免依赖完整 Alembic 链路。

设计动机:项目当前未配置 alembic.ini(docker-compose 启动钩子会跳过迁移),
对已运行的库新增列时,通过 ``ALTER TABLE ... ADD COLUMN IF NOT EXISTS``
在应用启动引导阶段幂等执行,保证模型与库结构一致,新部署 / 老库均安全。

所有迁移语句均需:
- 幂等(IF NOT EXISTS / IF EXISTS)
- 不阻断启动(异常仅日志)
- 仅做 ADD COLUMN / CREATE INDEX 等增量操作,不做破坏性 DROP
"""

from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import select, text

from common.db import AsyncSessionLocal

logger = logging.getLogger(__name__)

# 幂等增量 DDL 清单。每条均为可重复执行的增量变更。
# 新增列时:务必带 NOT NULL + server_default,保证老行回填默认值;允许 NULL 的列直接 NULL。
_IDEMPOTENT_DDL: tuple[str, ...] = (
    # User.name:显示名称(默认空串,前端空时回退到 email)
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS name VARCHAR(128) NOT NULL DEFAULT ''",
    # StrategyListing.is_system_default(SD-1):系统示范策略标记
    "ALTER TABLE strategy_listings ADD COLUMN IF NOT EXISTS is_system_default BOOLEAN NOT NULL DEFAULT false",
    # ---- 2026-07-25 新增:Trader 按用途分三个模型选择器(决策/分析/策略进化)----
    "ALTER TABLE traders ADD COLUMN IF NOT EXISTS decision_model VARCHAR(64) NULL",
    "ALTER TABLE traders ADD COLUMN IF NOT EXISTS analysis_model VARCHAR(64) NULL",
    "ALTER TABLE traders ADD COLUMN IF NOT EXISTS evolution_model VARCHAR(64) NULL",
    # ---- 2026-07-25 新增:Trader 绑定用户 API Key(指定下单用哪把 Key)----
    # 不加外键约束(避免 ALTER 时 IF NOT EXISTS 与 REFERENCES 语义冲突),
    # 由 apikey_service.delete_api_key 手动把引用此 Key 的 trader.api_key_id 置空
    "ALTER TABLE traders ADD COLUMN IF NOT EXISTS api_key_id UUID NULL",
    # ---- 2026-07-25 新增:套餐模板表(全局共享,管理员 CRUD,新租户按 plan_code 查本表)----
    # 幂等建表:已存在时跳过。字段与 PlanTemplate ORM 一致。
    # id 不加 server_default(ORM 的 Python default=_gen_uuid 在 INSERT 时填充);
    # features/is_active 等 server_default 确保裸 SQL INSERT 也有默认值。
    """CREATE TABLE IF NOT EXISTS plan_templates (
        id UUID PRIMARY KEY,
        code VARCHAR(64) NOT NULL UNIQUE,
        name VARCHAR(128) NOT NULL,
        name_en VARCHAR(128) NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        price_monthly NUMERIC(10,2) NOT NULL DEFAULT 0,
        max_traders INTEGER NOT NULL DEFAULT 1,
        max_llm_calls_month INTEGER NOT NULL DEFAULT 100,
        max_position_usd INTEGER NOT NULL DEFAULT 1000,
        features JSONB NOT NULL DEFAULT '{}'::jsonb,
        is_active BOOLEAN NOT NULL DEFAULT true,
        sort_order INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ
    )""",
    # ---- 2026-07-25 新增:Subscription.plan_code 关联 PlanTemplate.code ----
    # 新租户注册时(register_tenant)按 plan_code 查 PlanTemplate 取配额;
    # 老租户此列 NULL,回退到 plan 枚举值作为 plan_code。
    "ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS plan_code VARCHAR(64) NULL",
    # ---- ASO-4.1:TenantPluginInstallation.version 记录租户当前安装的插件版本 ----
    # 为 NULL 表示未指定版本(回退到 PluginManager 当前加载的实例版本)。
    # 老行回填 NULL,与原行为一致(原本就不持久化版本)。
    "ALTER TABLE tenant_plugin_installations ADD COLUMN IF NOT EXISTS version VARCHAR(64) NULL",
    # ---- H3(2026-07-26):持仓创建竞态防护 ----
    # 同一 (tenant_id, trader_id, exchange, symbol, side) 只能有一条 status='open' 的持仓。
    # 原普通 SELECT 无 FOR UPDATE,并发 tick 各自 INSERT 产生重复 Position 行,导致
    # 加仓 / 平仓逻辑错乱(只命中第一条,其余敞口丢失)。部分唯一索引(PARTIAL UNIQUE INDEX)
    # 仅约束 open 状态,允许历史 closed 行保留;并发 INSERT 时数据库层抛 IntegrityError,
    # 由 execution_orchestrator._apply_fill_to_position 捕获并降级为加仓。
    # 注意:exchange 是枚举列存字符串值(如 'binance'),side 存 'long'/'short'。
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_positions_open_per_trader_symbol_side "
    "ON positions (tenant_id, trader_id, exchange, symbol, side) "
    "WHERE status = 'open'",
    # ---- QF-P2-3(2026-07-26):邮箱验证 + Google Authenticator TOTP 二步验证 ----
    # email_verified:注册后默认 false,验证码激活后 true
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT false",
    # totp_secret:Google Authenticator 共享密钥(Base32,Fernet 加密存储);启用后非空
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_secret VARCHAR(512) NULL",
    # totp_enabled:是否启用 TOTP 二步验证
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_enabled BOOLEAN NOT NULL DEFAULT false",
    # ---- QF-RTA-1(2026-07-26):用户级真实盘授权字段 ----
    # False(默认)= 仅允许 testnet/demo 交易,True = 允许 is_testnet=False 的真实盘下单。
    # 与系统级开关 settings.real_trading_authorized_system 配合双重保护:
    # 任一为 False 即拒绝真实盘下单(见 ExecutionOrchestrator._check_real_trading_authorized)。
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS real_trading_authorized BOOLEAN NOT NULL DEFAULT false",
    # ---- QF-P2-4(2026-07-26):OAuth 第三方登录字段 ----
    # oauth_provider:登录来源(google/github/wechat/qq/apple);本地账户 NULL
    # oauth_subject:provider 返回的用户唯一 ID
    # avatar_url:provider 返回的头像 URL
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS oauth_provider VARCHAR(32) NULL",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS oauth_subject VARCHAR(255) NULL",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_url VARCHAR(512) NULL",
    # 2026-07-28(3role-e2e S-5):本地上传头像 base64(前端 /profile 头像上传真实落库,
    # 替代此前调用不存在端点 /api/v1/auth/me 的 404 死链)
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_data TEXT NULL",
    # 唯一索引:同一 provider + subject 仅能绑定一个用户(防重复注册)
    # WHERE oauth_provider IS NOT NULL:本地账户(provider=NULL)不受约束,允许多个 NULL
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_users_oauth_provider_subject ON users (oauth_provider, oauth_subject) WHERE oauth_provider IS NOT NULL",
    # ---- 2026-07-26:外部数据源快照表(多源免费数据持久化) ----
    # 由 ExternalDataPoller 周期性 upsert,供前端「外部数据源」页 + AI 决策消费。
    # Base.metadata.create_all 也会创建本表,此处显式 CREATE TABLE 兜底,
    # 确保旧库升级时(尚未运行 create_all 的版本)也能创建。
    """CREATE TABLE IF NOT EXISTS external_market_snapshots (
        id UUID PRIMARY KEY,
        source VARCHAR(32) NOT NULL,
        data_type VARCHAR(32) NOT NULL,
        symbol VARCHAR(64) NULL,
        asset_class VARCHAR(16) NOT NULL DEFAULT 'crypto',
        value DOUBLE PRECISION NULL,
        payload JSONB NOT NULL DEFAULT '{}'::jsonb,
        llm_summary TEXT NULL,
        fetch_status VARCHAR(16) NOT NULL DEFAULT 'success',
        fetch_error TEXT NULL,
        snapshot_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    # 唯一索引:同源同类型同资产同一秒只保留一条(防同秒重复拉取写入)
    """CREATE UNIQUE INDEX IF NOT EXISTS uq_external_snapshot_src_type_sym_time
        ON external_market_snapshots (source, data_type, symbol, snapshot_at)""",
    # 查询性能索引(若已存在则跳过)
    "CREATE INDEX IF NOT EXISTS ix_external_market_snapshots_source ON external_market_snapshots (source)",
    "CREATE INDEX IF NOT EXISTS ix_external_market_snapshots_data_type ON external_market_snapshots (data_type)",
    "CREATE INDEX IF NOT EXISTS ix_external_market_snapshots_symbol ON external_market_snapshots (symbol)",
    "CREATE INDEX IF NOT EXISTS ix_external_market_snapshots_snapshot_at ON external_market_snapshots (snapshot_at)",
    "CREATE INDEX IF NOT EXISTS ix_external_market_snapshots_fetch_status ON external_market_snapshots (fetch_status)",
    # ---- solo-017(2026-07-26):PluginSubmission 新增 ui_manifest / package_info 列 ----
    # ui_manifest:插件自定义 UI 视图声明(AST 提取),前端 PluginUIRenderer 据此渲染非配置表单 UI;
    # package_info:zip 包元信息(package_type/main_module/files),支持 zip 上传。
    # 老行回填空数组/空对象,与 .py 单文件上传行为一致。
    "ALTER TABLE plugin_submissions ADD COLUMN IF NOT EXISTS ui_manifest JSONB NOT NULL DEFAULT '[]'::jsonb",
    "ALTER TABLE plugin_submissions ADD COLUMN IF NOT EXISTS package_info JSONB NOT NULL DEFAULT '{}'::jsonb",
    # ---- solo-019 S-3(2026-07-26):对账日志表 ReconciliationLog ----
    # 由扩展后的 GhostPatrol 巡检循环周期写入,记录本地 vs 交易所差异(phantom / missing
    # / mismatch)。S-5 admin 对账中心页消费。Base.metadata.create_all 也会创建本表,
    # 此处显式 CREATE TABLE 兜底,确保旧库升级时(尚未运行 create_all 的版本)也能创建。
    #
    # solo-019 S-5 修复(2026-07-26):exchange / trade_type 列原声明为 VARCHAR,
    # 但 ORM 模型(ReconciliationLog.exchange / .trade_type)声明为 Enum(Exchange)/
    # Enum(TraderTradeType),导致查询 WHERE 时 SQLAlchemy 把 Enum 实例编译成 ENUM
    # 类型参数,与 VARCHAR 列比较报 "operator does not exist: character varying = exchange"。
    # 修复:DDL 直接用已存在的 exchange / trader_trade_type ENUM 类型(Base.metadata
    # create_all 已创建这两个 ENUM TYPE),与 ORM 一致。
    """CREATE TABLE IF NOT EXISTS reconciliation_logs (
        id UUID PRIMARY KEY,
        tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        exchange exchange NOT NULL,
        is_testnet BOOLEAN NOT NULL DEFAULT false,
        trade_type trader_trade_type NOT NULL,
        kind VARCHAR(32) NOT NULL,
        symbol VARCHAR(64) NOT NULL,
        side VARCHAR(8) NOT NULL DEFAULT 'flat',
        local_amount NUMERIC(36, 18) NULL,
        remote_amount NUMERIC(36, 18) NULL,
        detail TEXT NOT NULL DEFAULT '',
        detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        resolved_at TIMESTAMPTZ NULL,
        resolution VARCHAR(32) NULL,
        position_id UUID NULL,
        trader_id UUID NULL
    )""",
    # ---- solo-019 S-5(2026-07-26):幂等修复已存在的 reconciliation_logs 表 ----
    # 老库的表是 VARCHAR 列(上述 CREATE TABLE IF NOT EXISTS 不会改已存在表结构),
    # 需 ALTER COLUMN TYPE 转成 ENUM。用 DO 块 + information_schema 判断当前类型,
    # 仅在仍是 character varying 时才 ALTER,真正幂等(已是 ENUM 时跳过,避免重复重写表)。
    # USING 子句把 VARCHAR 值显式转成 ENUM(现有值都是有效枚举名,转换安全)。
    """DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'reconciliation_logs'
          AND column_name = 'exchange'
          AND data_type = 'character varying'
    ) THEN
        ALTER TABLE reconciliation_logs
            ALTER COLUMN exchange TYPE exchange USING exchange::exchange;
    END IF;
END $$;""",
    """DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'reconciliation_logs'
          AND column_name = 'trade_type'
          AND data_type = 'character varying'
    ) THEN
        ALTER TABLE reconciliation_logs
            ALTER COLUMN trade_type TYPE trader_trade_type USING trade_type::trader_trade_type;
    END IF;
END $$;""",
    "CREATE INDEX IF NOT EXISTS ix_reconciliation_logs_tenant_id ON reconciliation_logs (tenant_id)",
    "CREATE INDEX IF NOT EXISTS ix_reconciliation_logs_kind ON reconciliation_logs (kind)",
    "CREATE INDEX IF NOT EXISTS ix_reconciliation_logs_symbol ON reconciliation_logs (symbol)",
    "CREATE INDEX IF NOT EXISTS ix_reconciliation_logs_detected_at ON reconciliation_logs (detected_at)",
    "CREATE INDEX IF NOT EXISTS ix_reconciliation_logs_position_id ON reconciliation_logs (position_id)",
    "CREATE INDEX IF NOT EXISTS ix_reconciliation_logs_trader_id ON reconciliation_logs (trader_id)",
    # ---- 2026-07-27:NotificationPreference.event_types(通知事件类型订阅开关) ----
    # 前端通知页「通知事件类型」勾选(trade.open/trader.start/ai.decision 等)此前
    # 无持久化列,后端 Pydantic 模型忽略 event_types 字段导致刷新丢失。
    "ALTER TABLE notification_preferences ADD COLUMN IF NOT EXISTS event_types JSONB NOT NULL DEFAULT '{}'::jsonb",
    # ---- solo-006 续(2026-07-29 补录):Position 持仓保护列 ----
    # 模型 2026-07-26 已加 stop_loss_price / take_profit_price / protection_mode /
    # sl_order_id / tp_order_id,但存量库 positions 表缺列,导致 positions.monitor /
    # routes 查询报 UndefinedColumnError: 字段 positions.stop_loss_price 不存在。
    "ALTER TABLE positions ADD COLUMN IF NOT EXISTS stop_loss_price NUMERIC(36, 18) NULL",
    "ALTER TABLE positions ADD COLUMN IF NOT EXISTS take_profit_price NUMERIC(36, 18) NULL",
    "ALTER TABLE positions ADD COLUMN IF NOT EXISTS protection_mode VARCHAR(32) NULL",
    "ALTER TABLE positions ADD COLUMN IF NOT EXISTS sl_order_id VARCHAR(128) NULL",
    "ALTER TABLE positions ADD COLUMN IF NOT EXISTS tp_order_id VARCHAR(128) NULL",
    # ---- solo-019 S-6(2026-07-27):ApiKey.last_patrol_at(GhostPatrol 巡检完成时间戳)----
    # 区分"从未巡检"与"巡检无差异":前者 last_patrol_at IS NULL,后者有值但无 ReconciliationLog。
    # 允许 NULL(老行回填 NULL,符合"从未巡检"语义);GhostPatrol.run_once 完成时写入 now()。
    "ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS last_patrol_at TIMESTAMPTZ NULL",
    # ---- 2026-07-29:UserConfig.theme(UI 主题偏好持久化)----
    # 前端设置页主题切换此前仅写 localStorage,后端白名单静默丢弃 theme 字段,
    # 导致换设备/清缓存后主题丢失("设置不生效"投诉)。新增 theme 列,
    # 默认 dark-trader 与前端 DEFAULT_THEME 对齐。
    "ALTER TABLE user_configs ADD COLUMN IF NOT EXISTS theme VARCHAR(32) NOT NULL DEFAULT 'dark-trader'",
)


async def _backfill_trader_api_key_id() -> None:
    """回填老交易员的 api_key_id(2026-07-25 新增列)。

    对 ``api_key_id IS NULL`` 的 trader,按 ``tenant_id+exchange+config.is_testnet``
    取该租户该交易所最新一把 Key 写回,保持与旧版 ConnectionManager 行为一致
    (旧版就是按此组合取最新 Key)。查不到匹配 Key 则跳过(保留 NULL,
    用户可在编辑页手动补绑)。
    """
    try:
        from common.models import ApiKey, Exchange, Trader

        async with AsyncSessionLocal() as session:
            # 查所有 api_key_id 为空的 trader(不限制租户,系统级回填)
            result = await session.execute(
                select(Trader).where(Trader.api_key_id.is_(None))
            )
            traders = list(result.scalars().all())
            if not traders:
                return
            backfilled = 0
            for trader in traders:
                cfg = trader.config or {}
                is_testnet = bool(cfg.get("is_testnet", False))
                try:
                    exchange_val = trader.exchange
                    exchange_enum = (
                        exchange_val if isinstance(exchange_val, Exchange)
                        else Exchange(str(exchange_val).lower())
                    )
                except Exception:  # noqa: BLE001 - 交易所值异常跳过
                    continue
                key_result = await session.execute(
                    select(ApiKey)
                    .where(
                        ApiKey.tenant_id == trader.tenant_id,
                        ApiKey.exchange == exchange_enum,
                        ApiKey.is_testnet == is_testnet,
                    )
                    .order_by(ApiKey.created_at.desc())
                    .limit(1)
                )
                api_key = key_result.scalar_one_or_none()
                if api_key is None:
                    continue
                trader.api_key_id = api_key.id
                backfilled += 1
            if backfilled > 0:
                await session.commit()
                logger.info("回填 trader.api_key_id 完成:共 %d / %d 条", backfilled, len(traders))
            else:
                logger.info("回填 trader.api_key_id:无需回填(0/%d,均无匹配 Key)", len(traders))
    except Exception as exc:  # noqa: BLE001 - 回填失败不阻断启动
        logger.warning("回填 trader.api_key_id 失败(已跳过): %s", exc)


async def _seed_default_plan_templates() -> None:
    """首次启动时 seed 3 个默认套餐模板(2026-07-25 新增)。

    plan_templates 表为空时插入 free/pro/enterprise 三档默认套餐,
    配额与旧版 Plan 枚举默认值对齐(free:1/100/1000, pro:10/10000/10000,
    enterprise:50/100000/100000)。表非空时跳过(管理员已自定义)。
    """
    try:
        from common.models import PlanTemplate

        async with AsyncSessionLocal() as session:
            count_result = await session.execute(select(PlanTemplate).limit(1))
            if count_result.scalar_one_or_none() is not None:
                return  # 已有数据,不覆盖
            defaults = [
                PlanTemplate(
                    code="free", name="免费版", name_en="Free",
                    description="入门体验,1 个交易员席位,适合个人试用",
                    price_monthly=Decimal("0"),
                    max_traders=1, max_llm_calls_month=100, max_position_usd=1000,
                    features={"strategy_market": True, "options": False, "futures": True},
                    is_active=True, sort_order=1,
                ),
                PlanTemplate(
                    code="pro", name="专业版", name_en="Pro",
                    description="专业交易者,10 个交易员席位 + 万次 LLM 调用,适合进阶用户",
                    price_monthly=Decimal("49"),
                    max_traders=10, max_llm_calls_month=10000, max_position_usd=10000,
                    features={"strategy_market": True, "options": True, "futures": True},
                    is_active=True, sort_order=2,
                ),
                PlanTemplate(
                    code="enterprise", name="企业版", name_en="Enterprise",
                    description="企业级,50 个交易员席位 + 十万次 LLM 调用,适合团队/机构",
                    price_monthly=Decimal("299"),
                    max_traders=50, max_llm_calls_month=100000, max_position_usd=100000,
                    features={"strategy_market": True, "options": True, "futures": True},
                    is_active=True, sort_order=3,
                ),
            ]
            for tpl in defaults:
                session.add(tpl)
            await session.commit()
            logger.info("seed 默认套餐模板完成:新增 %d 档", len(defaults))
    except Exception as exc:  # noqa: BLE001 - seed 失败不阻断启动
        logger.warning("seed 默认套餐模板失败(已跳过): %s", exc)


async def ensure_schema() -> None:
    """启动时幂等执行增量 DDL,补齐模型新增列与缺失表。

    在 ``ensure_default_admin`` 之前调用,确保后续 ORM 写入新列 / 新表不会因结构缺失而失败。
    任意单条失败仅记录日志,不阻断应用启动。

    QF-P2-3(2026-07-26 修复):每条 DDL 用独立事务(savepoint)执行,
    避免单条失败导致整个事务进入 abort 状态、后续 DDL 全部跳过
    (PostgreSQL 事务中任一语句报错后,该事务后续语句均返回
    ``InFailedSQLTransactionError: current transaction is aborted``)。
    """
    failed = 0
    async with AsyncSessionLocal() as session:
        for stmt in _IDEMPOTENT_DDL:
            try:
                # 用 begin_nested(savepoint) 隔离每条 DDL,
                # 单条失败仅回滚 savepoint,不影响后续 DDL
                async with session.begin_nested():
                    await session.execute(text(stmt))
                # 提交 savepoint 释放,主事务保持可用
            except Exception as exc:  # noqa: BLE001 - 单条失败不阻断其余迁移
                failed += 1
                logger.warning("幂等迁移失败(已跳过): %s | 错误: %s", stmt, exc)
        # 全部 DDL 执行完毕后提交主事务(savepoint 已逐条提交)
        try:
            await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("幂等迁移主事务提交失败(回滚): %s", exc)
            await session.rollback()
    if failed:
        logger.warning("幂等迁移完成:%d 条失败(已跳过),%d 条成功", failed, len(_IDEMPOTENT_DDL) - failed)
    else:
        logger.info("幂等迁移完成:全部 %d 条已应用", len(_IDEMPOTENT_DDL))

    # 幂等补建缺失表:create_all 仅创建尚不存在的表,不触碰已有表结构。
    # 解决「老库只 ALTER 加列、新模型表(data_quality_logs / instruments / klines /
    # trade_history / strategy_memories / plan_templates 等)从未创建」导致查询 500 的问题。
    try:
        from common.db import engine
        from common.models import Base

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("幂等建表完成:已补齐缺失表")
    except Exception as exc:  # noqa: BLE001 - 建表失败不阻断应用启动
        logger.warning("幂等建表失败(已跳过): %s", exc)

    # ASO-3.1(2026-07-25):向 PostgreSQL role 枚举追加 'developer' 值。
    # 必须在 create_all 之后执行(因 ORM 元数据已含 developer,但 DB 中 enum 类型未更新);
    # 用独立 connection + autocommit 跑 ALTER TYPE,避免与主迁移事务冲突
    # (PG < 12 不允许 ALTER TYPE ADD VALUE 在事务内;PG 12+ 允许但同事务内不可使用)。
    await _add_developer_role_to_enum()
    # 2026-07-25 新增:回填老交易员 api_key_id(建表后执行,确保 api_keys 表已存在)
    await _backfill_trader_api_key_id()
    # 2026-07-25 新增:seed 默认套餐模板(建表后执行)
    await _seed_default_plan_templates()

    # QF-P4-1(2026-07-26):正式化 Alembic 迁移体系。
    # 在 ensure_schema 兜底逻辑之后,跑一次 ``alembic upgrade head`` 把
    # alembic_version 表推进到最新基线(0001)。失败不阻断启动 ——
    # 上方 ensure_schema 已用 IF NOT EXISTS + create_all 兜底保证 DB 结构可用,
    # alembic 仅为补充(记录版本化基线 + 后续增量迁移用),不替代 ensure_schema。
    # 用 asyncio.to_thread 把 alembic 同步 command API 调用丢到线程池,
    # 避免阻塞事件循环(alembic.command.upgrade 内部跑同步 DB 操作)。
    await _run_alembic_upgrade_head()


async def _run_alembic_upgrade_head() -> None:
    """QF-P4-1:运行 ``alembic upgrade head`` 把 DB 推进到最新迁移版本。

    用 alembic.command API(而非 subprocess)在进程内执行,共享 settings.database_url。
    失败仅 warning 日志,不抛出 —— ensure_schema 兜底已保证 DB 结构可用,
    alembic 失败只意味着 alembic_version 表未推进(下次启动会重试)。

    用 ``asyncio.to_thread`` 把同步 ``command.upgrade`` 调用丢到线程池:
    - alembic 内部仍是同步 SQLAlchemy API(我们在 env.py 用 async_engine_from_config
      把它包到事件循环里,但 command.upgrade 本身仍是同步入口);
    - 在 to_thread 中跑避免阻塞 FastAPI lifespan 事件循环。
    """
    import asyncio
    import os

    # alembic.ini 路径:容器内 /app/alembic.ini;本地宿主 backend/alembic.ini
    # common.migrations 模块路径反推:backend/common/migrations.py → backend/alembic.ini
    here = os.path.dirname(os.path.abspath(__file__))  # .../backend/common
    backend_root = os.path.dirname(here)  # .../backend
    alembic_ini = os.path.join(backend_root, "alembic.ini")

    if not os.path.exists(alembic_ini):
        # 未配置 alembic(老部署 / 本地无 alembic.ini),静默跳过
        logger.debug("alembic.ini 不存在(%s),跳过 alembic upgrade", alembic_ini)
        return

    def _upgrade_sync() -> None:
        from alembic import command
        from alembic.config import Config

        cfg = Config(alembic_ini)
        # 显式设 PYTHONPATH 兜底(env.py 内 from common.* import 需要);
        # prepend_sys_path = . 在 alembic.ini 已配置,通常足够,这里双保险。
        cfg.set_main_option("script_location", os.path.join(backend_root, "alembic"))
        # sqlalchemy.url 由 env.py 从 settings.database_url 注入,此处不覆盖
        command.upgrade(cfg, "head")

    try:
        # solo-003(2026-07-27):加 30 秒超时。
        # 根因:env.py 用 ``asyncio.run(run_async_migrations())`` 在 ``asyncio.to_thread``
        # 线程中创建新事件循环,与主线程 FastAPI lifespan 事件循环冲突,asyncpg 连接 DB
        # 可能卡住(不返回),阻塞 lifespan → KeyStore 同步无法执行 → settings 用旧 .env token
        # → Telegram 401 / 通知全失败。超时后跳过(ensure_schema 已兜底 DB 结构,
        # alembic_version 未推进不影响功能,下次启动重试)。
        await asyncio.wait_for(asyncio.to_thread(_upgrade_sync), timeout=30.0)
        logger.info("alembic upgrade head 完成:已推进到最新迁移版本")
    except asyncio.TimeoutError:
        logger.warning(
            "alembic upgrade head 超时(30s),已跳过(ensure_schema 已兜底 DB 结构;"
            "根因:env.py asyncio.run 在 to_thread 线程中与主事件循环冲突)"
        )
    except Exception as exc:  # noqa: BLE001 - alembic 失败不阻断应用启动
        logger.warning("alembic upgrade head 失败(已跳过,ensure_schema 已兜底): %s", exc)


async def _add_developer_role_to_enum() -> None:
    """ASO-3.1:向 PostgreSQL ``role`` 枚举类型追加 ``developer`` 值。

    ``users.role`` 列类型为 ``Enum(Role, name="role")``,新增枚举值后 ORM 元数据
    已含 developer,但 DB 中的 enum 类型尚未追加,直接 INSERT role='developer'
    会报 ``invalid input value for enum``。本函数幂等执行::

        ALTER TYPE role ADD VALUE IF NOT EXISTS 'developer'

    使用 ``engine.begin()`` 的独立 connection + 自动提交语义,避免与主迁移事务冲突。
    PG 12+ 支持 ``IF NOT EXISTS`` 与事务内执行(但同事务不可使用该新值,此处仅追加
    不使用,故安全)。PG < 12 不支持事务内 ALTER TYPE ADD VALUE,异常仅日志不阻断。
    """
    try:
        from common.db import engine
        from sqlalchemy import text

        async with engine.begin() as conn:
            # ALTER TYPE ADD VALUE 不能在 PG < 12 的事务内执行,PG 12+ 支持。
            # IF NOT EXISTS 保证幂等(已存在则跳过,不报错)。
            await conn.execute(text("ALTER TYPE role ADD VALUE IF NOT EXISTS 'developer'"))
        logger.info("幂等迁移完成:role 枚举已追加 'developer' 值")
    except Exception as exc:  # noqa: BLE001 - 失败不阻断启动,但需告警
        logger.warning("追加 role 枚举 developer 值失败(已跳过): %s", exc)
