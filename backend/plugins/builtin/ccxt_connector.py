"""CCXT 交易所连接器插件。

包装 ``execution.connection_manager.ConnectionManager`` 与
``execution.exchange_adapter.CCXTAdapter``,以 ``ConnectorPlugin`` 接口对外暴露。

设计要点:
- 不修改 execution 层核心逻辑,仅做适配;
- 连接复用由底层 ``ConnectionManager`` 保证(租户 + 交易所 + testnet 维度);
- ``supported_exchanges`` 动态取自 ccxt 已注册的交易所,过滤出常用集合;
- 生命周期与 ``ConnectionManager`` 单例对齐(start 启用健康检查,stop 释放连接)。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from plugins.base import ConnectorPlugin, PluginMetadata, PluginState, PluginType

logger = logging.getLogger(__name__)

# 内置支持的交易所(与 common.models.Exchange 枚举对齐)
# 动态检测 ccxt 是否提供该交易所,缺失则过滤掉
_BUILTIN_EXCHANGES: tuple[str, ...] = (
    "binance",
    "okx",
    "bybit",
    "gate",
    "bitget",
    "deribit",
)

# CCXT 支持的交易类型
_SUPPORTED_TRADE_TYPES: list[str] = ["spot", "futures", "options"]


class CCXTConnectorPlugin(ConnectorPlugin):
    """CCXT 交易所连接器插件。

    通过 ``get_adapter`` 获取底层 ``ExchangeConnection``(含已认证的
    ``CCXTAdapter``),供订单管理 / 持仓查询 / 余额查询使用。
    """

    metadata = PluginMetadata(
        name="ccxt_connector",
        version="0.1.0",
        type=PluginType.connector,
        description="CCXT 统一交易所连接器,支持现货 / 合约 / 期权",
        author="cc",
        dependencies=[],
        config_schema={
            "type": "object",
            "properties": {
                "timeout_ms": {"type": "integer", "default": 15000},
                "max_retries": {"type": "integer", "default": 2},
            },
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._cm: Any = None  # ConnectionManager,惰性注入
        self._supported: list[str] = []

    # ---- 生命周期 ----

    async def initialize(self, config: dict[str, Any]) -> None:
        """初始化:获取 ConnectionManager 单例,探测 ccxt 支持的交易所。"""
        self._config = dict(config)
        # 惰性导入避免 plugins 包初始化时强依赖 execution(便于单元测试)
        from execution.connection_manager import get_connection_manager

        self._cm = get_connection_manager()
        # 探测 ccxt 实际支持的交易所
        try:
            import ccxt.async_support as ccxt

            available = set(dir(ccxt))
            self._supported = [e for e in _BUILTIN_EXCHANGES if e in available]
        except Exception as exc:  # noqa: BLE001
            logger.warning("探测 ccxt 交易所列表失败,使用内置默认: %s", exc)
            self._supported = list(_BUILTIN_EXCHANGES)

    async def start(self) -> None:
        """启动:连接管理器后台健康检查由首次 get_connection 触发,此处仅标记状态。"""
        self._set_state(PluginState.running)
        logger.info("CCXTConnectorPlugin 已启动,支持交易所: %s", self._supported)

    async def stop(self) -> None:
        """停止:关闭所有底层连接(应用停机时调用)。"""
        if self._cm is not None:
            try:
                await self._cm.close_all()
            except Exception as exc:  # noqa: BLE001
                logger.warning("关闭 ConnectionManager 异常: %s", exc)
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        """健康检查:连接管理器始终可用(单实例),返回 True。

        具体连接健康度由 ``ConnectionManager.health_check`` 在后台任务中维护,
        调用方可通过 ``get_adapter`` 获取连接后用 ``adapter.ping()`` 细粒度校验。
        """
        return self._cm is not None

    # ---- ConnectorPlugin 接口 ----

    async def get_adapter(
        self, tenant_id: Any, exchange: str, is_testnet: bool = False
    ) -> Any:
        """获取指定租户 + 交易所的连接(含 adapter)。

        委托给 ``ConnectionManager.get_connection``,自动复用 / 重连。
        返回 ``ExchangeConnection`` 实例;调用方通过 ``conn.adapter`` 访问
        ``CCXTAdapter``。
        """
        if self._cm is None:
            raise RuntimeError("CCXTConnectorPlugin 未初始化")
        from common.models import Exchange

        # tenant_id 兼容 str / UUID
        tid = uuid.UUID(str(tenant_id)) if not isinstance(tenant_id, uuid.UUID) else tenant_id
        return await self._cm.get_connection(tid, Exchange(exchange), is_testnet)

    def supported_exchanges(self) -> list[str]:
        """返回 ccxt 实际可用的内置交易所列表。"""
        return list(self._supported)

    def supported_trade_types(self) -> list[str]:
        """返回支持的交易类型:spot / futures / options。"""
        return list(_SUPPORTED_TRADE_TYPES)


__all__ = ["CCXTConnectorPlugin"]
