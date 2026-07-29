"""策略市场服务:上架 / 浏览 / 对比 / 订阅 / 分润 / 绩效计算。

``StrategyMarketService`` 封装策略市场的全部业务逻辑:

- 上架(``list_strategy``):基于作者名下真实运行中的 AI 交易员发布策略,
  要求历史绩效达标(运行 > 30 天、年化夏普 > 0.5),策略参数从源交易员自动
  提取以保证可复制;
- 浏览(``browse``):按收益 / 夏普 / 订阅数 / 时间排序,支持策略类型筛选与分页;
- 对比(``compare``):多策略绩效并排对比;
- 订阅(``subscribe``):按月费结算,按 ``OWNER_REVENUE_SHARE``(默认 80% 作者 /
  20% 平台)分润,并复制策略参数到订阅租户名下新创建的 AI 交易员(跟单);
- 取消订阅(``unsubscribe``);
- 绩效曲线(``get_performance_curve``):返回历史绩效快照序列;
- 绩效定时计算(``recompute_performance``):每日从源交易员真实 ``Position``
  聚合累计收益率 / 年化夏普 / 最大回撤 / 胜率,落库并刷新缓存。

绩效公式(基于已平仓持仓的 ``realized_pnl`` 与 ``closed_at``):
- 累计收益率 = Σ realized_pnl / 初始资金(capital_usd);
- 日收益率序列 = 按日聚合 realized_pnl / capital,年化夏普 = mean/std * √365
  (加密 7x24,按 365 天年化),std 用总体标准差;
- 最大回撤 = 累计收益曲线 peak-to-trough 的最大跌幅(正数);
- 胜率 = 盈利平仓数 / 总平仓数。
"""

from __future__ import annotations

import logging
import statistics
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import (
    Position,
    PositionStatus,
    Trader,
    TraderRiskLevel,
    TraderStatus,
)
from common.rls import set_tenant_id
from strategy_market.models import (
    ListingStatus,
    StrategyListing,
    StrategyPerformance,
    StrategySubscription,
    SubscriptionStatus,
)

logger = logging.getLogger(__name__)

# 分润:作者收入占比(其余归平台)。默认 80% / 20%。
OWNER_REVENUE_SHARE: float = 0.8
# 上架绩效门槛:最小运行天数与最小年化夏普
MIN_RUN_DAYS: int = 30
MIN_SHARPE: float = 0.5
# 绩效年化因子(加密 7x24,按 365 天年化)
ANNUALIZATION_FACTOR: float = 365.0 ** 0.5
# 浏览默认分页
DEFAULT_PAGE_SIZE: int = 20
MAX_PAGE_SIZE: int = 100


class StrategyMarketService:
    """策略市场服务(无状态,方法均为 async,各自管理会话)。"""

    # ---------------- 上架 ----------------

    async def list_strategy(
        self,
        owner_tenant_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        source_trader_id: uuid.UUID,
        name: str,
        description: str = "",
        price: Decimal | float | int = Decimal("0"),
        monthly_fee: Decimal | float | int = Decimal("0"),
    ) -> StrategyListing:
        """上架策略:基于作者名下真实交易员发布,需绩效达标。

        流程:
        1. 在作者租户上下文下加载源交易员,校验归属与状态;
        2. 聚合源交易员已平仓持仓,计算绩效指标;
        3. 校验运行 > 30 天且年化夏普 > 0.5,否则拒绝上架;
        4. 从源交易员提取可复制参数(exchange / trade_type / symbols /
           strategy_config / capital_usd / risk_level 等);
        5. 创建 ``StrategyListing``(status=active),缓存最新绩效。

        Raises:
            ValueError: 源交易员不存在 / 不归属作者 / 绩效不达标。
        """
        # 在作者租户上下文下读取源交易员与其平仓持仓(RLS 隔离)
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, owner_tenant_id)
            trader = await session.get(Trader, source_trader_id)
            if trader is None:
                raise ValueError("源交易员不存在或无权访问")
            if trader.tenant_id != owner_tenant_id:
                raise ValueError("源交易员不归属当前租户")
            if trader.status == TraderStatus.created:
                raise ValueError("源交易员尚未启动,无历史绩效")

            result = await session.execute(
                select(Position)
                .where(
                    Position.trader_id == source_trader_id,
                    Position.status == PositionStatus.closed,
                )
                .order_by(Position.closed_at.asc())
            )
            closed_positions = list(result.scalars().all())
            metrics = self._compute_metrics(closed_positions, trader)

            # 提取可复制参数(订阅时据此在跟单租户重建交易员)
            params = self._extract_copy_params(trader)

        # 校验绩效门槛
        run_days = int(metrics.get("run_days", 0))
        sharpe = float(metrics.get("sharpe", 0.0))
        if run_days < MIN_RUN_DAYS:
            raise ValueError(
                f"绩效不达标:运行 {run_days} 天 < {MIN_RUN_DAYS} 天"
            )
        if sharpe < MIN_SHARPE:
            raise ValueError(
                f"绩效不达标:年化夏普 {sharpe:.3f} < {MIN_SHARPE}"
            )

        listing = StrategyListing(
            owner_tenant_id=owner_tenant_id,
            owner_user_id=owner_user_id,
            source_trader_id=source_trader_id,
            name=name,
            description=description,
            strategy_type=trader.strategy_plugin,
            params=params,
            perf_metrics=metrics,
            subscription_count=0,
            price=Decimal(str(price)),
            monthly_fee=Decimal(str(monthly_fee)),
            status=ListingStatus.active,
        )
        async with AsyncSessionLocal() as session:
            session.add(listing)
            await session.commit()
            await session.refresh(listing)

        logger.info(
            "策略上架 listing=%s owner_tenant=%s strategy=%s sharpe=%.3f run_days=%d",
            listing.id, owner_tenant_id, listing.strategy_type, sharpe, run_days,
        )
        return listing

    # ---------------- 浏览 ----------------

    async def browse(
        self,
        strategy_type: str | None = None,
        sort: str = "sharpe",
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        is_system_default: bool | None = None,
    ) -> dict[str, Any]:
        """浏览策略市场(仅 active),按指定字段排序并分页。

        sort 取值:sharpe / returns / subscription_count / created_at(默认 sharpe)。
        ``is_system_default``:None=全部(默认)/ True=仅系统示范策略 / False=仅用户上架。
        返回 ``{"items": [...], "total": N, "page": p, "page_size": ps}``。
        """
        page = max(1, page)
        page_size = max(1, min(page_size, MAX_PAGE_SIZE))

        async with AsyncSessionLocal() as session:
            stmt = select(StrategyListing).where(
                StrategyListing.status == ListingStatus.active
            )
            if strategy_type:
                stmt = stmt.where(StrategyListing.strategy_type == strategy_type)
            if is_system_default is not None:
                stmt = stmt.where(
                    StrategyListing.is_system_default.is_(is_system_default)
                )
            result = await session.execute(stmt)
            listings = list(result.scalars().all())

        # 排序键:perf_metrics 为 JSONB 缓存,在 Python 侧排序(市场目录规模有限)
        def _key(l: StrategyListing) -> float:
            perf = l.perf_metrics or {}
            if sort == "returns":
                return float(perf.get("returns", 0.0))
            if sort == "subscription_count":
                return float(l.subscription_count or 0)
            if sort == "created_at":
                # 时间倒序由 reverse=True 处理,此处返回时间戳
                ts = (l.created_at or datetime.min.replace(tzinfo=timezone.utc)).timestamp()
                return ts
            # 默认 sharpe
            return float(perf.get("sharpe", 0.0))

        # 全部按倒序:数值降序(sharpe/returns/订阅数)/ 时间最新优先(created_at)
        listings.sort(key=_key, reverse=True)

        total = len(listings)
        start = (page - 1) * page_size
        page_items = listings[start : start + page_size]
        return {
            "items": page_items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    # ---------------- 详情 / 对比 / 绩效曲线 ----------------

    async def get_listing(self, listing_id: uuid.UUID) -> StrategyListing | None:
        """获取上架策略详情。"""
        async with AsyncSessionLocal() as session:
            return await session.get(StrategyListing, listing_id)

    async def compare(
        self, listing_ids: list[uuid.UUID]
    ) -> list[dict[str, Any]]:
        """对比多策略绩效:并排返回每个策略的详情 + 最新绩效 + 曲线摘要。"""
        if not listing_ids:
            return []
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(StrategyListing).where(StrategyListing.id.in_(listing_ids))
            )
            listings = {l.id: l for l in result.scalars().all()}
            # 取每个策略的绩效曲线(全部,正序)
            perf_result = await session.execute(
                select(StrategyPerformance)
                .where(StrategyPerformance.listing_id.in_(listing_ids))
                .order_by(
                    StrategyPerformance.listing_id.asc(),
                    StrategyPerformance.timestamp.asc(),
                )
            )
            curves: dict[uuid.UUID, list[StrategyPerformance]] = {}
            for snap in perf_result.scalars().all():
                curves.setdefault(snap.listing_id, []).append(snap)

        out: list[dict[str, Any]] = []
        for lid in listing_ids:
            listing = listings.get(lid)
            if listing is None:
                continue
            curve = curves.get(lid, [])
            out.append(
                {
                    "listing": listing,
                    "perf_metrics": listing.perf_metrics or {},
                    "curve": curve,
                }
            )
        return out

    async def get_performance_curve(
        self, listing_id: uuid.UUID
    ) -> list[StrategyPerformance]:
        """返回指定策略的绩效曲线(按时间正序的快照列表)。"""
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(StrategyPerformance)
                .where(StrategyPerformance.listing_id == listing_id)
                .order_by(StrategyPerformance.timestamp.asc())
            )
            return list(result.scalars().all())

    # ---------------- 订阅 / 取消订阅 ----------------

    async def subscribe(
        self,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        listing_id: uuid.UUID,
    ) -> StrategySubscription:
        """订阅策略:结算订阅费 + 分润 + 复制策略参数到新跟单交易员。

        流程:
        1. 校验上架策略存在且 active;
        2. 校验该租户未处于 active 订阅(避免重复订阅);
        3. 按月费结算,按 ``OWNER_REVENUE_SHARE`` 拆分作者 / 平台收入;
        4. 通过 ``TraderEngine.create_trader`` 在订阅租户名下创建跟单交易员
           (复制上架策略参数),受租户配额约束;
        5. 落库订阅记录,上架策略订阅数 +1。

        Raises:
            ValueError: 策略不可订阅 / 已订阅 / 跟单交易员创建失败。
        """
        from ai.trader_engine import get_trader_engine

        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            # 校验已有 active 订阅
            existing = await session.execute(
                select(StrategySubscription).where(
                    StrategySubscription.tenant_id == tenant_id,
                    StrategySubscription.listing_id == listing_id,
                    StrategySubscription.status == SubscriptionStatus.active,
                )
            )
            if existing.scalar_one_or_none() is not None:
                raise ValueError("已订阅该策略,请先取消后再订阅")

        listing = await self.get_listing(listing_id)
        if listing is None:
            raise ValueError("上架策略不存在")
        if listing.status != ListingStatus.active:
            raise ValueError(f"策略不可订阅(状态={listing.status.value})")

        fee = Decimal(str(listing.monthly_fee))
        # 系统示范策略(SD-1)monthly_fee=0,自然免分润:fee=0 → owner/platform 收入均为 0
        if getattr(listing, "is_system_default", False):
            logger.info(
                "订阅系统示范策略 listing=%s(%s),免分润(免费)",
                listing_id, listing.strategy_type,
            )
        owner_revenue = Decimal(str(float(fee) * OWNER_REVENUE_SHARE)).quantize(
            Decimal("0.01")
        )
        platform_revenue = (fee - owner_revenue).quantize(Decimal("0.01"))

        # 复制策略参数到订阅租户新建跟单交易员
        trader_config = self._build_trader_config(listing, user_id)
        try:
            trader = await get_trader_engine().create_trader(tenant_id, trader_config)
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("订阅创建跟单交易员失败 listing=%s: %s", listing_id, exc)
            raise ValueError(f"跟单交易员创建失败: {exc}") from exc

        subscription = StrategySubscription(
            tenant_id=tenant_id,
            user_id=user_id,
            listing_id=listing_id,
            trader_id=trader.id,
            status=SubscriptionStatus.active,
            fee_paid=fee,
            owner_revenue=owner_revenue,
            platform_revenue=platform_revenue,
        )
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            session.add(subscription)
            # 上架策略订阅计数 +1(全局表,无需租户上下文,但同会话无妨)
            listing_ref = await session.get(StrategyListing, listing_id)
            if listing_ref is not None:
                listing_ref.subscription_count = (listing_ref.subscription_count or 0) + 1
            await session.commit()
            await session.refresh(subscription)

        logger.info(
            "策略订阅 sub=%s tenant=%s listing=%s trader=%s fee=%s owner_rev=%s plat_rev=%s",
            subscription.id, tenant_id, listing_id, trader.id, fee, owner_revenue,
            platform_revenue,
        )
        return subscription

    async def unsubscribe(
        self, tenant_id: uuid.UUID, listing_id: uuid.UUID
    ) -> StrategySubscription | None:
        """取消订阅:标记 cancelled,上架策略订阅数 -1,并停止跟单交易员。

        停止交易员失败不影响取消结果(仅记录日志)。
        """
        from ai.trader_engine import get_trader_engine

        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            result = await session.execute(
                select(StrategySubscription).where(
                    StrategySubscription.tenant_id == tenant_id,
                    StrategySubscription.listing_id == listing_id,
                    StrategySubscription.status == SubscriptionStatus.active,
                )
            )
            sub = result.scalar_one_or_none()
            if sub is None:
                return None
            sub.status = SubscriptionStatus.cancelled
            sub.cancelled_at = datetime.now(tz=timezone.utc)
            trader_id = sub.trader_id
            # 订阅计数 -1(不低于 0)
            listing_ref = await session.get(StrategyListing, listing_id)
            if listing_ref is not None:
                listing_ref.subscription_count = max(
                    0, (listing_ref.subscription_count or 0) - 1
                )
            await session.commit()
            await session.refresh(sub)

        # 停止跟单交易员(失败不回滚取消)
        if trader_id is not None:
            try:
                await get_trader_engine().stop_trader(trader_id, close_positions=False)
            except Exception as exc:  # noqa: BLE001
                logger.warning("取消订阅后停止跟单交易员 %s 失败: %s", trader_id, exc)

        logger.info("取消订阅 sub=%s tenant=%s listing=%s", sub.id, tenant_id, listing_id)
        return sub

    async def list_my_listings(
        self, owner_tenant_id: uuid.UUID
    ) -> list[StrategyListing]:
        """返回某租户(作者)名下的全部上架策略。"""
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(StrategyListing)
                .where(StrategyListing.owner_tenant_id == owner_tenant_id)
                .order_by(StrategyListing.created_at.desc())
            )
            return list(result.scalars().all())

    async def list_my_subscriptions(
        self, tenant_id: uuid.UUID
    ) -> list[StrategySubscription]:
        """返回某租户的全部订阅记录(RLS 隔离)。"""
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            result = await session.execute(
                select(StrategySubscription)
                .where(StrategySubscription.tenant_id == tenant_id)
                .order_by(StrategySubscription.subscribed_at.desc())
            )
            return list(result.scalars().all())

    # ---------------- 推理模型生成策略 ----------------

    async def generate_strategy_from_prompt(self, prompt: str) -> dict[str, Any]:
        """根据自然语言需求,用 DeepSeek-Pro 生成策略并注册为插件。

        委托 ``ai.strategy_generator.generate_and_register_strategy`` 完成完整流程:
        生成代码 -> AST 校验 -> 回测验证 -> 写入 ``ai/rules/generated_<uuid>.py``
        -> 注册到 ``PluginManager`` + ``PluginRegistry``。

        Args:
            prompt: 自然语言策略需求描述。

        Returns:
            ``{"success": bool, "plugin_name": str|None, "code": str,
               "backtest": dict, "error": str|None}``;成功时 ``backtest`` 含
            sharpe / max_drawdown / total_return / trade_count。
        """
        from ai.strategy_generator import generate_and_register_strategy

        result = await generate_and_register_strategy(prompt)
        if result.get("success"):
            logger.info(
                "策略生成并注册成功 plugin=%s sharpe=%s max_dd=%s",
                result.get("plugin_name"),
                (result.get("backtest") or {}).get("sharpe"),
                (result.get("backtest") or {}).get("max_drawdown"),
            )
        else:
            logger.warning(
                "策略生成失败 prompt=%s error=%s",
                prompt[:120],
                result.get("error"),
            )
        return result

    # ---------------- 绩效定时计算 ----------------

    async def recompute_performance(self) -> int:
        """绩效定时计算:遍历所有有源交易员的 active 上架策略,聚合真实平仓
        持仓计算绩效,落库当日快照(已存在则更新)并刷新 ``perf_metrics`` 缓存。

        Returns:
            本次成功刷新的策略数。
        """
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(StrategyListing).where(
                    StrategyListing.status == ListingStatus.active,
                    StrategyListing.source_trader_id.is_not(None),
                )
            )
            listing_ids = [l.id for l in result.scalars().all()]

        refreshed = 0
        for lid in listing_ids:
            try:
                ok = await self._recompute_one(lid)
                if ok:
                    refreshed += 1
            except Exception as exc:  # noqa: BLE001 - 单策略失败不影响其他
                logger.warning("刷新策略 %s 绩效失败: %s", lid, exc)
        logger.info("绩效定时计算完成,刷新 %d/%d 个策略", refreshed, len(listing_ids))
        return refreshed

    async def _recompute_one(self, listing_id: uuid.UUID) -> bool:
        """计算单个策略的绩效并落库当日快照。"""
        async with AsyncSessionLocal() as session:
            listing = await session.get(StrategyListing, listing_id)
            if listing is None or listing.source_trader_id is None:
                return False
            # 在作者租户上下文下读取源交易员与平仓持仓(RLS)
            await set_tenant_id(session, listing.owner_tenant_id)
            trader = await session.get(Trader, listing.source_trader_id)
            if trader is None:
                return False
            result = await session.execute(
                select(Position)
                .where(
                    Position.trader_id == listing.source_trader_id,
                    Position.status == PositionStatus.closed,
                )
                .order_by(Position.closed_at.asc())
            )
            closed_positions = list(result.scalars().all())
            metrics = self._compute_metrics(closed_positions, trader)

            now = datetime.now(tz=timezone.utc)
            today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            # 当日已有快照则更新,否则新增
            snap_result = await session.execute(
                select(StrategyPerformance).where(
                    StrategyPerformance.listing_id == listing_id,
                    StrategyPerformance.timestamp >= today_start,
                )
            )
            snap = snap_result.scalar_one_or_none()
            if snap is None:
                snap = StrategyPerformance(
                    listing_id=listing_id,
                    timestamp=now,
                    returns=float(metrics.get("returns", 0.0)),
                    sharpe=float(metrics.get("sharpe", 0.0)),
                    max_drawdown=float(metrics.get("max_drawdown", 0.0)),
                    win_rate=float(metrics.get("win_rate", 0.0)),
                )
                session.add(snap)
            else:
                snap.returns = float(metrics.get("returns", 0.0))
                snap.sharpe = float(metrics.get("sharpe", 0.0))
                snap.max_drawdown = float(metrics.get("max_drawdown", 0.0))
                snap.win_rate = float(metrics.get("win_rate", 0.0))
                snap.timestamp = now

            listing.perf_metrics = metrics
            await session.commit()
            return True

    # ---------------- 绩效计算(纯函数) ----------------

    @staticmethod
    def _compute_metrics(
        closed_positions: list[Position], trader: Trader
    ) -> dict[str, Any]:
        """从已平仓持仓聚合绩效:累计收益率 / 年化夏普 / 最大回撤 / 胜率。

        - 收益率基于 ``realized_pnl`` 与初始资金(``trader.capital_usd``);
          capital 为 0 时回退到已平仓持仓的名义本金之和,避免除零;
        - 日收益率序列按 ``closed_at`` 日期聚合,夏普按 365 天年化;
        - 最大回撤为累计收益曲线 peak-to-trough 最大跌幅(正数);
        - 胜率 = 盈利平仓数 / 总平仓数;
        - run_days = 源交易员创建至今的天数(绩效门槛用)。
        """
        pnls: list[float] = []
        for p in closed_positions:
            try:
                pnls.append(float(p.realized_pnl or 0))
            except (TypeError, ValueError):
                pnls.append(0.0)

        capital = float(trader.capital_usd or 0)
        if capital <= 0:
            # 回退:用已平仓持仓名义本金之和
            notional = 0.0
            for p in closed_positions:
                try:
                    notional += float(p.amount or 0) * float(p.entry_price or 0)
                except (TypeError, ValueError):
                    continue
            capital = notional if notional > 0 else 1.0

        total_pnl = sum(pnls)
        returns = total_pnl / capital if capital > 0 else 0.0

        # 按日聚合 realized_pnl
        daily: dict[Any, float] = {}
        for p, pnl in zip(closed_positions, pnls):
            ts = getattr(p, "closed_at", None)
            if ts is None:
                continue
            day = ts.date() if hasattr(ts, "date") else ts
            daily[day] = daily.get(day, 0.0) + pnl
        sorted_days = sorted(daily.keys())
        daily_pnls = [daily[d] for d in sorted_days]
        daily_rets = [dp / capital for dp in daily_pnls] if capital > 0 else []

        # 年化夏普(mean/std * √365);数据不足或 std=0 时为 0
        sharpe = 0.0
        if len(daily_rets) >= 2:
            mean_ret = statistics.mean(daily_rets)
            std_ret = statistics.pstdev(daily_rets)
            if std_ret > 0:
                sharpe = mean_ret / std_ret * ANNUALIZATION_FACTOR

        # 最大回撤(累计收益曲线 peak-to-trough)
        cum = 0.0
        peak = 0.0
        max_dd = 0.0
        for r in daily_rets:
            cum += r
            if cum > peak:
                peak = cum
            dd = peak - cum
            if dd > max_dd:
                max_dd = dd

        # 胜率
        wins = sum(1 for pnl in pnls if pnl > 0)
        win_rate = wins / len(pnls) if pnls else 0.0

        # 运行天数(源交易员创建至今)
        created = getattr(trader, "created_at", None)
        run_days = 0
        if created is not None:
            try:
                run_days = max(
                    0,
                    int(
                        (
                            datetime.now(tz=timezone.utc) - created
                        ).total_seconds()
                        // 86400
                    ),
                )
            except Exception:  # noqa: BLE001
                run_days = 0

        return {
            "returns": returns,
            "sharpe": sharpe,
            "max_drawdown": max_dd,
            "win_rate": win_rate,
            "run_days": run_days,
            "trade_count": len(pnls),
            "total_pnl": total_pnl,
            "capital": capital,
        }

    # ---------------- 参数提取 / 跟单交易员构造 ----------------

    @staticmethod
    def _extract_copy_params(trader: Trader) -> dict[str, Any]:
        """从源交易员提取可复制参数(订阅时据此在跟单租户重建交易员)。"""
        return {
            "exchange": trader.exchange.value if hasattr(trader.exchange, "value") else str(trader.exchange),
            "trade_type": trader.trade_type.value if hasattr(trader.trade_type, "value") else str(trader.trade_type),
            "symbols": list(trader.symbols or []),
            "strategy_plugin": trader.strategy_plugin,
            "strategy_config": dict(trader.config or {}),
            "capital_usd": float(trader.capital_usd or 0),
            "risk_level": trader.risk_level.value if hasattr(trader.risk_level, "value") else str(trader.risk_level),
            "ai_engine_plugin": trader.ai_engine_plugin,
            "llm_model": trader.llm_model,
        }

    @staticmethod
    def _build_trader_config(
        listing: StrategyListing, user_id: uuid.UUID
    ) -> dict[str, Any]:
        """根据上架策略参数构造 ``TraderEngine.create_trader`` 所需 config。"""
        params = listing.params or {}
        exchange = params.get("exchange") or "binance"
        trade_type = params.get("trade_type") or "spot"
        symbols = params.get("symbols") or []
        strategy_plugin = params.get("strategy_plugin") or listing.strategy_type
        strategy_config = params.get("strategy_config") or {}
        capital_usd = params.get("capital_usd", 0)
        risk_level = params.get("risk_level", TraderRiskLevel.medium.value)
        ai_engine_plugin = params.get("ai_engine_plugin")
        llm_model = params.get("llm_model")

        return {
            "user_id": str(user_id),
            "name": f"{listing.name}-copy",
            "exchange": exchange,
            "trade_type": trade_type,
            "symbols": list(symbols),
            "strategy_plugin": strategy_plugin,
            "ai_engine_plugin": ai_engine_plugin,
            "llm_model": llm_model,
            "risk_level": risk_level,
            "capital_usd": capital_usd,
            "config": dict(strategy_config),
        }


def get_strategy_market_service() -> StrategyMarketService:
    """返回策略市场服务实例(无状态单例语义)。"""
    return StrategyMarketService()


__all__ = [
    "StrategyMarketService",
    "get_strategy_market_service",
    "OWNER_REVENUE_SHARE",
    "MIN_RUN_DAYS",
    "MIN_SHARPE",
]
