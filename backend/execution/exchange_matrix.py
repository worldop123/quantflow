"""交易所能力矩阵:主流交易所现货 / 合约 / 期权支持情况与 testnet(模拟盘)能力。

本模块基于 CCXT 能力标记(``exchange.has``)与各交易所官方 testnet 文档调研,
为上层(连接管理、交易员创建、风控)提供统一的交易所能力查询入口。

数据来源(截至 2025 年):
- CCXT 官方文档 https://docs.ccxt.com/ (各交易所 ``has`` 能力标记 / sandbox 支持);
- 各交易所官方 testnet 文档:
  - Binance: https://testnet.binance.vision(现货)、https://testnet.binancefuture.com(合约);
  - OKX: 模拟盘(Demo Trading),同域名 + 请求头 ``x-simulated-trading: 1``;
  - Bybit: https://testnet.bybit.com(现货 / 合约 / 期权);
  - Gate: 合约 testnet(现货无公开 testnet);
  - Bitget: 官方 testnet(现货 / 合约);
  - Deribit: https://test.deribit.io(合约 / 期权);
  - Kraken: 无官方 testnet;
  - KuCoin: 沙箱环境(现货 / 合约);
  - Hyperliquid: https://api-testnet.hyperliquid.xyz(DEX 永续合约 testnet)。

注意:能力矩阵随交易所策略更新可能变化,接入新交易所前请以官方文档为准。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


# 交易类型字面量(与 ``common.models.TraderTradeType`` 取值一致,但独立定义避免反向耦合)
TradeType = Literal["spot", "futures", "options"]


@dataclass(frozen=True)
class ExchangeCapability:
    """单个交易所的能力描述。

    Attributes:
        exchange_id: ccxt 交易所标识(如 ``"binance"``,与 ``ccxt.<exchange_id>`` 对应)。
        name: 交易所展示名。
        spot_supported: 是否支持现货。
        futures_supported: 是否支持合约(永续 / 交割)。
        options_supported: 是否支持期权。
        testnet_spot: 现货是否有 testnet。
        testnet_futures: 合约是否有 testnet。
        testnet_options: 期权是否有 testnet。
        testnet_config: 启用 testnet 的 ccxt 配置片段(传给 ``TestnetManager`` 应用)。
            常见键:``sandbox``(是否调用 ``set_sandbox_mode(True)``)、
            ``urls``(覆盖 ccxt ``urls['api']``)、``headers``(附加请求头)、
            ``options``(ccxt ``options`` 配置)。
        ccxt_has: ccxt ``exchange.has`` 关键能力标记快照(现货/合约/期权限定 + 行情/下单能力)。
    """

    exchange_id: str
    name: str
    spot_supported: bool
    futures_supported: bool
    options_supported: bool
    testnet_spot: bool
    testnet_futures: bool
    testnet_options: bool
    testnet_config: dict[str, Any] = field(default_factory=dict)
    ccxt_has: dict[str, bool] = field(default_factory=dict)

    def supports(self, trade_type: TradeType, is_testnet: bool) -> bool:
        """是否支持指定交易类型(可选 testnet)。

        - ``is_testnet=False``:仅看主网能力(``*_supported``);
        - ``is_testnet=True``:同时要求该交易类型有 testnet(``testnet_*``)。
        """
        if trade_type == "spot":
            main = self.spot_supported
            test = self.testnet_spot
        elif trade_type == "futures":
            main = self.futures_supported
            test = self.testnet_futures
        elif trade_type == "options":
            main = self.options_supported
            test = self.testnet_options
        else:  # 防御性:未知交易类型
            return False
        return main and (test or not is_testnet)


# ---------------- 预定义能力矩阵 ----------------


def _cap(
    exchange_id: str,
    name: str,
    *,
    spot: bool,
    futures: bool,
    options: bool,
    t_spot: bool,
    t_futures: bool,
    t_options: bool,
    testnet_config: dict[str, Any] | None = None,
    ccxt_has: dict[str, bool] | None = None,
) -> ExchangeCapability:
    """构造 ExchangeCapability 的简写工厂(布尔字段一目了然)。"""
    return ExchangeCapability(
        exchange_id=exchange_id,
        name=name,
        spot_supported=spot,
        futures_supported=futures,
        options_supported=options,
        testnet_spot=t_spot,
        testnet_futures=t_futures,
        testnet_options=t_options,
        testnet_config=testnet_config or {},
        ccxt_has=ccxt_has or {},
    )


EXCHANGE_MATRIX: dict[str, ExchangeCapability] = {
    # ---- Binance:现货 / 合约 / 期权;testnet 现货 + 合约(期权无 testnet) ----
    "binance": _cap(
        "binance",
        "Binance",
        spot=True,
        futures=True,
        options=True,  # Binance Options(部分区域 / 接口,ccxt 支持有限)
        t_spot=True,
        t_futures=True,
        t_options=False,
        testnet_config={
            # Binance 已弃用期货 sandbox 模式,统一改用 demo.binance.com 模拟盘
            # (enable_demo_trading(True) 切到 urls['demo'] 域名,覆盖现货+合约)。
            # 参考: 参考文档库/ccxt-binance-demo-trading.md,来源 ccxt issue #29099。
            "demo": True,
            "urls": {"demo": "https://demo-fapi.binance.com"},
        },
        ccxt_has={
            "spot": True,
            "future": True,
            "option": True,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- OKX:现货 / 合约 / 期权;模拟盘全支持(同域名 + x-simulated-trading 头) ----
    "okx": _cap(
        "okx",
        "OKX",
        spot=True,
        futures=True,
        options=True,
        t_spot=True,
        t_futures=True,
        t_options=True,
        testnet_config={
            # OKX 模拟盘(Demo Trading):与主网同域名,通过请求头标记模拟交易
            "sandbox": True,
            "headers": {"x-simulated-trading": "1"},
        },
        ccxt_has={
            "spot": True,
            "future": True,
            "option": True,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- Bybit:现货 / 合约 / 期权;testnet 全支持 ----
    "bybit": _cap(
        "bybit",
        "Bybit",
        spot=True,
        futures=True,
        options=True,
        t_spot=True,
        t_futures=True,
        t_options=True,
        testnet_config={
            # set_sandbox_mode(True) 切换到 testnet.bybit.com
            "sandbox": True,
        },
        ccxt_has={
            "spot": True,
            "future": True,
            "option": True,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- Gate:现货 / 合约;期权不支持;合约有 testnet,现货无 testnet ----
    "gate": _cap(
        "gate",
        "Gate",
        spot=True,
        futures=True,
        options=False,
        t_spot=False,
        t_futures=True,
        t_options=False,
        testnet_config={
            # Gate 合约 testnet 通过 set_sandbox_mode(True) 启用;现货无公开 testnet
            "sandbox": True,
        },
        ccxt_has={
            "spot": True,
            "future": True,
            "option": False,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- Bitget:现货 / 合约;期权不支持;现货 + 合约均有 testnet ----
    "bitget": _cap(
        "bitget",
        "Bitget",
        spot=True,
        futures=True,
        options=False,
        t_spot=True,
        t_futures=True,
        t_options=False,
        testnet_config={
            "sandbox": True,
        },
        ccxt_has={
            "spot": True,
            "future": True,
            "option": False,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- Deribit:仅合约 + 期权(无现货);testnet 合约 + 期权 ----
    "deribit": _cap(
        "deribit",
        "Deribit",
        spot=False,
        futures=True,
        options=True,
        t_spot=False,
        t_futures=True,
        t_options=True,
        testnet_config={
            # set_sandbox_mode(True) 切换到 test.deribit.io
            "sandbox": True,
        },
        ccxt_has={
            "spot": False,
            "future": True,
            "option": True,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- Kraken:现货 + 合约(Kraken Futures);期权不支持;无官方 testnet ----
    "kraken": _cap(
        "kraken",
        "Kraken",
        spot=True,
        futures=True,  # 经由 Kraken Futures(cf)设施
        options=False,
        t_spot=False,
        t_futures=False,
        t_options=False,
        testnet_config={},  # Kraken 无官方 testnet / sandbox
        ccxt_has={
            "spot": True,
            "future": True,
            "option": False,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- KuCoin:现货 + 合约;期权不支持;现货 + 合约有 sandbox ----
    "kucoin": _cap(
        "kucoin",
        "KuCoin",
        spot=True,
        futures=True,
        options=False,
        t_spot=True,
        t_futures=True,
        t_options=False,
        testnet_config={
            # KuCoin 沙箱通过 set_sandbox_mode(True) 启用
            "sandbox": True,
        },
        ccxt_has={
            "spot": True,
            "future": True,
            "option": False,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- Hyperliquid:DEX 永续合约(无现货 / 期权);有 testnet ----
    "hyperliquid": _cap(
        "hyperliquid",
        "Hyperliquid",
        spot=False,
        futures=True,  # DEX 永续合约(perp)
        options=False,
        t_spot=False,
        t_futures=True,
        t_options=False,
        testnet_config={
            # Hyperliquid testnet:覆盖 api 地址为 testnet 端点
            "sandbox": True,
            "urls": {"api": "https://api-testnet.hyperliquid.xyz"},
        },
        ccxt_has={
            "spot": False,
            "future": True,
            "option": False,
            "fetchOHLCV": True,
            "createOrder": True,  # 钱包签名下单
            "fetchBalance": True,
        },
    ),
    # ---- 补充:BitMEX(衍生品为主,有成熟 testnet) ----
    "bitmex": _cap(
        "bitmex",
        "BitMEX",
        spot=False,  # 以永续 / 交割合约为主
        futures=True,
        options=False,
        t_spot=False,
        t_futures=True,
        t_options=False,
        testnet_config={
            # set_sandbox_mode(True) 切换到 testnet.bitmex.com
            "sandbox": True,
        },
        ccxt_has={
            "spot": False,
            "future": True,
            "option": False,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- 补充:MEXC(现货 + 合约;无公开 testnet) ----
    "mexc": _cap(
        "mexc",
        "MEXC",
        spot=True,
        futures=True,
        options=False,
        t_spot=False,
        t_futures=False,
        t_options=False,
        testnet_config={},  # MEXC 无公开 testnet
        ccxt_has={
            "spot": True,
            "future": True,
            "option": False,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- 补充:HTX(原 Huobi,现货 + 合约;无官方 testnet) ----
    "htx": _cap(
        "htx",
        "HTX",
        spot=True,
        futures=True,  # Huobi DM 合约
        options=False,
        t_spot=False,
        t_futures=False,
        t_options=False,
        testnet_config={},  # HTX 无官方 testnet
        ccxt_has={
            "spot": True,
            "future": True,
            "option": False,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
    # ---- 补充:Coinbase(现货 + 合约;无公开 testnet) ----
    "coinbase": _cap(
        "coinbase",
        "Coinbase",
        spot=True,
        futures=True,  # Coinbase Advanced 期货(部分区域)
        options=False,
        t_spot=False,
        t_futures=False,
        t_options=False,
        testnet_config={},  # Coinbase 无公开交易 testnet
        ccxt_has={
            "spot": True,
            "future": True,
            "option": False,
            "fetchOHLCV": True,
            "createOrder": True,
            "fetchBalance": True,
        },
    ),
}


# ---------------- 查询函数 ----------------


def get_capability(exchange_id: str) -> ExchangeCapability:
    """获取指定交易所的能力描述。

    Raises:
        ValueError: 交易所不在能力矩阵中。
    """
    cap = EXCHANGE_MATRIX.get(exchange_id)
    if cap is None:
        raise ValueError(f"未在能力矩阵中找到交易所: {exchange_id!r}")
    return cap


def is_supported(
    exchange_id: str, trade_type: TradeType, is_testnet: bool = False
) -> bool:
    """检查指定交易所是否支持给定交易类型(可选 testnet)。

    未登记的交易所返回 ``False``。
    """
    cap = EXCHANGE_MATRIX.get(exchange_id)
    if cap is None:
        return False
    return cap.supports(trade_type, is_testnet)


def get_supported_exchanges(trade_type: TradeType, is_testnet: bool = False) -> list[str]:
    """返回所有支持指定交易类型(可选 testnet)的交易所 id 列表。

    结果按 ``EXCHANGE_MATRIX`` 定义顺序返回。
    """
    return [
        cap.exchange_id
        for cap in EXCHANGE_MATRIX.values()
        if cap.supports(trade_type, is_testnet)
    ]


__all__ = [
    "TradeType",
    "ExchangeCapability",
    "EXCHANGE_MATRIX",
    "get_capability",
    "is_supported",
    "get_supported_exchanges",
]
