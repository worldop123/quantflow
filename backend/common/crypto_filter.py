"""加密货币 symbol 过滤器(共享模块)。

2026-07-28 修复:OKX 与 Binance swap 均上币了大量代币化美股(AAPL/NVDA/TSLA/JNJ/
ADBE/SNOW/FWDI/HPE...),此前用 Binance swap bases 做交叉引用完全失效——股票 base
同样出现在 Binance swap 中,导致过滤器把股票当加密币放行,OKX 实盘全部开在股票上
(ADBE/SNOW/FWDI/JNJ/HPE),MA 交叉策略对股票 0% 胜率,实盘持续亏损。

正确做法:用 **Binance spot** bases 做交叉引用。Binance spot 是纯加密交易所现货,
不上代币化股票/ETF/商品,471 个 base 覆盖全部主流加密币(BTC/ETH/SOL/...),且
不含任何股票代码。此法 + OKX 独有加密白名单 + 已知股票黑名单,三重过滤确保只交易
真正的加密货币。

本模块被 trader_engine(交易员 effective_symbols 解析)和 dispatcher(机会调度匹配)
共用,避免过滤逻辑分散导致不一致(dispatcher 绕过 trader_engine 过滤的 bug 根因)。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

# 缓存:(exchange) -> (timestamp, set[str] of crypto bases)
# TTL 10 分钟(Instrument 表增删低频,避免每轮 tick / 每次调度打 DB)。
_CRYPTO_BASES_CACHE: dict[str, tuple[float, frozenset[str]]] = {}
_CRYPTO_BASES_CACHE_TTL_SEC: float = 600.0
_CACHE_LOCK: asyncio.Lock | None = None


def _get_lock() -> asyncio.Lock:
    global _CACHE_LOCK
    if _CACHE_LOCK is None:
        _CACHE_LOCK = asyncio.Lock()
    return _CACHE_LOCK


# OKX 独有的加密货币 base(Binance spot 无此交易对但确为加密项目)。
# 2026-07-28 重大修复:经审计,原白名单 103 个 "OKX-only" 条目(不在 Binance spot)中
# 大量是代币化股票(ALAB=Astera Labs, CRCL=Circle, CRWV=CoreWeave, IREN=Iris Energy,
# OSCR=Oscar Health, RDW=Redwire, POET=POET Technologies...),无法可靠区分加密币与股票。
# 而 Binance spot 交叉引用已覆盖 471 个纯加密 base(BTC/ETH/SOL/OKB/CRO/PEPE/...),
# OKX 过滤后仍有 286 个可交易加密币,覆盖面足够。故清空白名单,仅依赖 Binance spot +
# 黑名单双重过滤,宁可漏过少量 OKX 独有小币,绝不放行股票(用户核心诉求:不要亏损)。
_OKX_ONLY_CRYPTO_BASES: frozenset[str] = frozenset()

# 已知代币化美股 / ETF / 商品代码黑名单(纵深防御)。
# 即使 Binance spot 交叉引用漏放(理论上不会,因为 spot 不含股票),黑名单兜底拦截。
# 来源:OKX / Binance swap 上线的代币化美股 + ETF + 商品合约 + 原白名单中误含的股票。
_KNOWN_NON_CRYPTO_BASES: frozenset[str] = frozenset({
    # 美股(AAPL=Apple, NVDA=Nvidia, TSLA=Tesla, JNJ=Johnson&Johnson, ...)
    "AAPL", "NVDA", "TSLA", "JNJ", "ADBE", "SNOW", "FWDI", "HPE",
    "AMZN", "MSFT", "GOOGL", "META", "NFLX", "INTC", "AMD", "BA",
    "DIS", "NKE", "PYPL", "CRM", "ORCL", "SAP", "SHOP", "SQ",
    "COIN", "HOOD", "PLTR", "U", "RBLX", "DDOG", "ZM", "DOCU",
    "SPCE", "NKLA", "PLUG", "FCEL", "RUN", "SEDG", "ENPH",
    "MSTR", "MARA", "RIOT", "CLSK", "WULF", "HUT", "BITF", "HIVE",
    "BTBT", "CAN", "EBON", "SOS", "UPST", "SOFI", "AFRM", "OPEN",
    "Z", "BABA", "JD", "PDD", "BIDU", "NIO", "LI", "XPEV",
    "TME", "BILI", "NTES", "WB", "DADA", "VIPS", "RLX", "TIGR",
    "FUTU", "ATHM", "HTHT", "LFC", "PTR", "SNP", "CEO", "HNP",
    # ETF
    "SPY", "QQQ", "DIA", "IWM", "VOO", "VTI", "EEM", "EFA", "AGG",
    "GLD", "SLV", "TLT", "HYG", "LQD", "ARKK", "ARKW", "ARKG", "ARKF", "ARKQ",
    "XLF", "XLE", "XLK", "XLV", "XLI", "XLP", "XLY", "XLB", "XLU", "XLC",
    "SMH", "SOXX", "XBI", "IBB", "KWEB", "CWEB", "FXI", "MCHI", "ASHR",
    # 代币化 AI 公司股票(OKX 上线)
    "ANTHROPIC", "OPENAI", "MINIMAX", "ZHIPU",
    # 半导体 / 硬件公司股票
    "SKHYNIX", "SKHY", "TSM", "ASML", "MU", "AVGO", "QCOM", "TXN",
    "NXPI", "STM", "INFY", "WIT", "TSEM", "LRCX", "AMAT", "KLAC",
    "MRVL", "WOLF", "ON", "ADI", "LSCC", "MRVL", "ALAB",
    # 矿企 / 计算 / AI 基础设施股票
    "IREN", "CRWV", "APP", "CORZ", "GDEN",
    # 金融科技 / 互联网股票
    "CRCL", "OSCR", "RDW", "POET", "SPCX",
    # 2026-07-28 补充:OKX 代币化股票,经实盘亏损确认(非加密资产)
    # 注意:仅添加确认为股票/ETF 的代码,不要误加加密币(APE/BOME/LQTY/KAITO 等是合法加密币)
    "INFQ", "USAR", "AEHR", "APLD", "RIVN", "WEN", "PENG",
    "MRVLB", "WDCB",
    # 2026-07-28 第二次补充:经 crypto_filter 验证确认绕过过滤器的代币化股票
    # (Binance swap 上线但非加密资产,此前 futures 数据源放行)
    # CRWD=CrowdStrike(美股), RESOLV=实盘虚假暴利确认非真实加密币(+1366USDT 异常)
    # CRDO=Credo Technology(美股半导体),经实盘开仓确认绕过过滤器
    "CRWD", "RESOLV", "CRDO",
    # 商品(XAU=黄金, XAG=白银, XPT=铂金, XPD=钯金)
    "XAU", "XAG", "XPT", "XPD",
    # 原白名单中无法确认为加密币的 OKX-only 条目(统一拦截,保守策略)
    "PIPPIN", "DOOD", "GIGGLE", "MEGA", "KORU", "MERL", "MUU", "MVLL",
    "NBIS", "NIGHT", "RAVE", "RIVER", "SAHARA", "SAPIEN", "SENT", "SHAZ",
    "SIGN", "SOON", "SOPH", "STRC", "TRIA", "TRUST", "USELESS", "VVV",
    "WET", "SPACE", "ARX", "AZTEC", "BASED", "BLEND", "CBRS", "COAI",
    "DRDR", "EDGE", "KGEN", "LAB", "LIGHT", "LUNR", "NOW", "OL", "ORDER",
    "PROS", "RAM", "RLS", "ROBO", "RECALL", "UP", "SPK",
})


async def get_crypto_bases() -> frozenset[str]:
    """获取加密货币 base 集合(带缓存)。

    来源:
    1. Binance spot 活跃交易对的 base(纯加密,不含股票/ETF/商品)—— 唯一来源;
    2. OKX 独有加密白名单(当前为空,见 _OKX_ONLY_CRYPTO_BASES 说明)。

    2026-07-28 重大修复(第二次):此前同时使用 Binance futures/swap bases 做补充来源,
    导致代币化美股(CRWD=CrowdStrike、RESOLV、...)绕过黑名单被当作加密币放行——
    Binance swap 上线了大量代币化股票,黑名单永远追不全。用户核心诉求"不要亏损",
    故彻底移除 futures/swap 数据源,只保留 Binance spot(纯加密交易所现货,471 个 base,
    永不含股票)。代价:MOG/RATS 等仅 futures 上线的小币不再交易,但安全 >> 覆盖面。

    结果缓存 10 分钟。黑名单(is_crypto_symbol 中检查)始终优先于本集合。

    Returns:
        加密货币 base 大写集合;DB 异常时返回空集合(降级,仅依赖黑名单)。
    """
    async with _get_lock():
        cached = _CRYPTO_BASES_CACHE.get("global")
        now = time.monotonic()
        if cached is not None and (now - cached[0]) < _CRYPTO_BASES_CACHE_TTL_SEC:
            return cached[1]

        bases: set[str] = set(_OKX_ONLY_CRYPTO_BASES)
        try:
            from sqlalchemy import select
            from common.db import AsyncSessionLocal
            from common.models import Instrument

            async with AsyncSessionLocal() as session:
                # 1) Binance spot —— 纯加密,唯一来源(不含股票/ETF/商品)
                result = await session.execute(
                    select(Instrument.base).where(
                        Instrument.exchange == "binance",
                        Instrument.market_type == "spot",
                        Instrument.is_active.is_(True),
                        Instrument.is_testnet.is_(False),
                    ).distinct()
                )
                for row in result.all():
                    if row[0]:
                        bases.add(str(row[0]).upper())
                # 注意:不再使用 Binance futures/swap bases —— 该来源包含大量代币化
                # 美股(CRWD/RESOLV/...),黑名单永远追不全,导致 OKX 实盘开在股票上持续亏损。
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "crypto_filter: 加载 Binance bases 失败(降级用白名单): %s", exc,
            )

        result_set = frozenset(bases)
        _CRYPTO_BASES_CACHE["global"] = (now, result_set)
        logger.info(
            "crypto_filter: 加密 base 集合已刷新: %d 个(Binance spot only,纯加密无股票)",
            len(result_set),
        )
        return result_set


async def is_crypto_symbol(symbol: str) -> bool:
    """判断一个 symbol 是否为加密货币交易对。

    三重过滤:
    1. base 不在已知股票/ETF/商品黑名单中(黑名单优先,直接拦截);
    2. base 在加密 base 集合中(Binance spot + OKX 白名单);
    3. 黑名单优先级最高:即使 base 恰好在加密集合中(理论不会),黑名单仍拦截。

    Args:
        symbol: 交易对,如 "BTC/USDT:USDT"、"ADBE/USDT"(ccxt 格式)。

    Returns:
        True = 加密货币;False = 股票/ETF/商品/未知。
    """
    if not symbol:
        return False
    # 提取 base:symbol 格式 "BASE/QUOTE" 或 "BASE/QUOTE:SETTLE"
    base = symbol.split("/")[0].upper() if "/" in symbol else symbol.upper()

    # 1) 黑名单优先拦截(纵深防御)
    if base in _KNOWN_NON_CRYPTO_BASES:
        return False

    # 2) 白名单 / Binance spot 交叉引用
    # 2026-07-28 修复:Binance 对低价币用 "1000" / "1000000" 前缀满足最小名义价值,
    # 如 1000RATS、1000000MOG、1000PEPE、1000SHIB 等。这些是合法加密币,
    # 需去除前缀后再与 Binance spot bases 交叉引用(spot 中存的是 "RATS"/"MOG"/"PEPE")。
    crypto_bases = await get_crypto_bases()
    if base in crypto_bases:
        return True
    # 尝试去除 Binance 数量前缀后重新匹配
    for prefix in ("1000000", "10000", "1000"):
        if base.startswith(prefix) and len(base) > len(prefix):
            stripped = base[len(prefix):]
            if stripped in _KNOWN_NON_CRYPTO_BASES:
                return False
            if stripped in crypto_bases:
                return True
    return False


def is_crypto_symbol_sync(symbol: str) -> bool | None:
    """同步快速判断(仅查黑名单 + 内存缓存,无 DB 查询)。

    用于无法 await 的同步路径(如 dispatcher._matches 静态方法)。
    缓存未命中时返回 None(调用方应降级到 async 版本或放行由后续 async 校验拦截)。

    Returns:
        True/False = 缓存命中可判定;None = 缓存未命中,需 async 校验。
    """
    if not symbol:
        return False
    base = symbol.split("/")[0].upper() if "/" in symbol else symbol.upper()

    # 黑名单始终可用(编译期常量)
    if base in _KNOWN_NON_CRYPTO_BASES:
        return False

    cached = _CRYPTO_BASES_CACHE.get("global")
    if cached is not None:
        crypto_bases = cached[1]
        if base in crypto_bases:
            return True
        # 2026-07-28:去除 Binance "1000"/"1000000" 前缀后重新匹配
        for prefix in ("1000000", "10000", "1000"):
            if base.startswith(prefix) and len(base) > len(prefix):
                stripped = base[len(prefix):]
                if stripped in _KNOWN_NON_CRYPTO_BASES:
                    return False
                if stripped in crypto_bases:
                    return True
        return False
    return None


def invalidate_cache() -> None:
    """清除缓存(测试 / Instrument 同步后强制刷新用)。"""
    _CRYPTO_BASES_CACHE.clear()


__all__ = [
    "get_crypto_bases",
    "is_crypto_symbol",
    "is_crypto_symbol_sync",
    "invalidate_cache",
]
