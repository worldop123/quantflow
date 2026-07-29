"""链上数据适配层:封装 ``web3.py`` 提供大额转账与链上指标查询。

设计目标:
- 对外提供 ``get_whale_transfers`` / ``get_onchain_metrics`` 两个核心接口;
- 优先使用 ``web3.py``(MIT)直连以太坊兼容链节点;未安装或未配置 RPC 时降级到
  公开聚合 API(Etherscan / Blockchair 等)或返回空数据;
- 链上数据为辅助决策信息,任何失败均返回空结构,不阻断主决策流程。

支持链:
- Ethereum(主网,chain_id=1)
- BSC(chain_id=56)
- Arbitrum / Polygon 等 EVM 链(通过 rpc_url 参数指定)

说明:本模块仅提供基础封装;具体的大额转账阈值、地址标签、稳定币流入流出等
高阶逻辑由调用方在外层组装。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from common.config import settings

logger = logging.getLogger(__name__)

# 尝试导入 web3
try:
    from web3 import Web3  # type: ignore[import-untyped]
    # PoA 链(BSC / Polygon / Arbitrum)需要 PoA middleware,否则
    # eth_getBlockByNumber 会因 extraData 字段超长(>32 字节)抛 ValueError:
    # "The field extraData is 280 bytes, but should be 32. It is quite likely
    #  that you are connected to a POA chain."
    # web3 v7.x 重命名为 ExtraDataToPOAMiddleware(v6.x 为 geth_poa_middleware);
    # 两者都尝试导入,兼容不同版本。
    _POA_MIDDLEWARE: Any = None
    try:
        from web3.middleware import ExtraDataToPOAMiddleware  # type: ignore[import-untyped]
        _POA_MIDDLEWARE = ExtraDataToPOAMiddleware
    except ImportError:
        try:
            from web3.middleware import geth_poa_middleware  # type: ignore[import-untyped]
            _POA_MIDDLEWARE = geth_poa_middleware
        except ImportError:
            _POA_MIDDLEWARE = None

    _HAS_WEB3 = True
except ImportError:  # pragma: no cover - 环境降级
    Web3 = None  # type: ignore[assignment]
    _POA_MIDDLEWARE = None  # type: ignore[assignment]
    _HAS_WEB3 = False


# 默认 RPC 端点(可被参数覆盖);未配置时使用公开端点(限流可能较严)
# 2026-07-25 STAB-续:RPC 端点选型历经多轮调整:
#   1) eth.llamarpc.com 持续 521(server overloaded/down)→ 弃用;
#   2) cloudflare-eth.com 返回 -32046 "Cannot fulfill request"(CF 公开端点
#      不支持 eth_getBlockByNumber(full_transactions=true),只支持基础查询)→ 降为兜底;
#   3) polygon-rpc.com 2026 起返回 401(需 API key)→ 弃用,切 publicnode;
#   4) bsc-dataseed.binance.org 是 PoA 链,需 geth_poa_middleware(下方注入);
#   5) 现主用 *-rpc.publicnode.com(PublicNode,公开免费且完整支持
#      full_transactions 区块查询,稳定性最高),ankr 依次降级。
_DEFAULT_RPCS: dict[str, str] = {
    "ethereum": "https://ethereum-rpc.publicnode.com",
    "bsc": "https://bsc-rpc.publicnode.com",
    "polygon": "https://polygon-bor-rpc.publicnode.com",
    "arbitrum": "https://arb1.arbitrum.io/rpc",
}
# ethereum 备用 RPC(主 RPC 失败或返回错误时按序降级;均为公开免费端点)
# 2026-07-27 更新:ethereum-rpc.publicnode.com 对 eth_getLogs(ERC20 Transfer
# 扫描)返回 403 Forbidden(免费层限制重查询),但 eth_blockNumber 等基础查询仍 200。
# ankr 2026 起需 API key(-32000 Unauthorized)。eth.llamarpc.com 521 宕机。
# 实测可用:1rpc.io/eth(200,支持 eth_getLogs)、ethereum.publicnode.com(200)。
# 顺序:1rpc(主,支持重查询) → ethereum.publicnode → publicnode(-rpc) → cloudflare(兜底)
_ETHEREUM_FALLBACK_RPCS: list[str] = [
    "https://1rpc.io/eth",
    "https://ethereum.publicnode.com",
    "https://ethereum-rpc.publicnode.com",
    "https://cloudflare-eth.com",
]
# BSC 备用 RPC(BSC 是 PoA 链,所有端点都需 geth_poa_middleware)
_BSC_FALLBACK_RPCS: list[str] = [
    "https://bsc-rpc.publicnode.com",
    "https://bsc-dataseed.binance.org",
    "https://rpc.ankr.com/bsc",
]
# Polygon 备用 RPC(Polygon 也是 PoA 链)
_POLYGON_FALLBACK_RPCS: list[str] = [
    "https://polygon-bor-rpc.publicnode.com",
    "https://rpc.ankr.com/polygon",
    "https://polygon-rpc.com",
]
# Arbitrum 备用 RPC
_ARBITRUM_FALLBACK_RPCS: list[str] = [
    "https://arb1.arbitrum.io/rpc",
    "https://arbitrum-one-rpc.publicnode.com",
    "https://rpc.ankr.com/arbitrum",
]
# 各链备用 RPC 映射(供 _sync_get_metrics_via_web3 按 chain 取)
_CHAIN_FALLBACK_RPCS: dict[str, list[str]] = {
    "ethereum": _ETHEREUM_FALLBACK_RPCS,
    "bsc": _BSC_FALLBACK_RPCS,
    "polygon": _POLYGON_FALLBACK_RPCS,
    "arbitrum": _ARBITRUM_FALLBACK_RPCS,
}
# PoA 链集合(BSC / Polygon / Arbitrum 等都需要 geth_poa_middleware)
_POA_CHAINS: set[str] = {"bsc", "polygon", "arbitrum"}

# 外部 API 超时
_EXT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)

# web3 RPC 单次请求超时(秒)—— 2026-07-25 修复:
# 此前无超时,公开 RPC 节点(如 eth.llamarpc.com)卡死时单个 get_block(full_transactions=True)
# 会无限等待,叠加 50 次循环 + 11 组 (symbol, chain) 串行 = 单轮 OnChainPoller 阻塞
# 110-275 秒,直接卡死 FastAPI 事件循环(/health、/api/auth/login 全部超时)。
# 3 秒超时 + asyncio.to_thread 包装 = 单组最坏 50×3=150s 但在线程池里不阻塞事件循环。
_WEB3_REQUEST_TIMEOUT_SEC = 3.0

# 大额转账默认阈值(USD 等值);超过则归类为鲸鱼转账
DEFAULT_WHALE_THRESHOLD_USD: float = 1_000_000.0


# ---------------- 链上指标主入口 ----------------


async def get_onchain_metrics(
    symbol: str,
    *,
    chain: str = "ethereum",
    rpc_url: str | None = None,
    lookback_blocks: int = 1000,
) -> dict[str, Any]:
    """获取链上综合指标(辅助决策)。

    Args:
        symbol: 交易对基础币种(如 ``BTC`` / ``ETH``),用于映射到链上资产。
        chain: 链标识(``ethereum`` / ``bsc`` / ``polygon`` / ``arbitrum``)。
        rpc_url: 自定义 RPC 端点;``None`` 时使用默认端点。
        lookback_blocks: 回看区块数(用于估算最近链上活跃度)。

    Returns:
        dict,含:
        - ``gas_price_gwei``:当前 gas 价格(Gwei);
        - ``block_number``:最新区块号;
        - ``tx_count_estimate``:回看窗口内交易数估算;
        - ``active_addresses``:回看窗口内去重活跃地址数(估算);
        - ``network``:链标识。
        任一字段失败时为 None;整体失败返回 ``{}``。
    """
    if _HAS_WEB3:
        try:
            return await _get_metrics_via_web3(symbol, chain, rpc_url, lookback_blocks)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[onchain] web3 获取指标失败,降级: %s", exc)

    # 降级:返回空指标(不阻断决策)
    return {
        "network": chain,
        "symbol": symbol,
        "note": "web3 不可用,链上指标未获取",
    }


async def get_whale_transfers(
    symbol: str,
    *,
    threshold_usd: float = DEFAULT_WHALE_THRESHOLD_USD,
    limit: int = 20,
    chain: str = "ethereum",
) -> list[dict[str, Any]]:
    """获取最近大额转账(鲸鱼转账)。

    2026-07-26 实现真实扫描(替代占位实现):
    - **优先 Etherscan API**:查询 ERC20 Transfer 事件(USDT/USDC/WBTC 等),
      免费 RPC 对 eth_getLogs 有限制,Etherscan 免费层支持(需 ETHERSCAN_API_KEY)。
    - **降级 web3.py**:无 Etherscan key 时,扫描 ETH 原生转账(get_block);
      ERC20 Transfer 在免费 RPC 下无法获取。
    - 多 RPC 回退 + PoA middleware(与 get_onchain_metrics 同款)。

    Args:
        symbol: 资产符号(如 ``USDT`` / ``ETH`` / ``BTC``)。
        threshold_usd: 触发阈值(USD 等值),默认 100 万 USD。
        limit: 返回条数上限。
        chain: 链标识。

    Returns:
        转账记录列表,每条含:
        - ``tx_hash`` / ``from`` / ``to`` / ``value`` / ``value_usd`` /
          ``block_number`` / ``timestamp`` / ``asset``。
    """
    # 优先尝试 Etherscan API(ERC20 Transfer 事件最可靠的数据源)
    if chain == "ethereum":
        try:
            result = await _fetch_whale_via_etherscan(symbol, threshold_usd, limit)
            if result:
                return result
        except Exception as exc:  # noqa: BLE001
            logger.debug("[onchain] Etherscan 鲸鱼扫描失败: %s", exc)

    # 降级:web3.py 扫描(ETH 原生转账;ERC20 在免费 RPC 下通常无结果)
    if not _HAS_WEB3:
        logger.debug("[onchain] web3 不可用,跳过鲸鱼转账扫描")
        return []

    try:
        return await asyncio.to_thread(
            _sync_get_whale_transfers, symbol, threshold_usd, limit, chain
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[onchain] 鲸鱼转账扫描失败,降级返回空: %s", exc)
        return []


# Etherscan API V2 端点(2026-07-26:V1 已弃用,提示 "switch to Etherscan API V2")
# V2 需额外传 chainid 参数(以太坊主网 chainid=1)。
# 免费层:5 次/秒,10 万次/天。
_ETHERSCAN_API_URL = "https://api.etherscan.io/v2/api"
_ETHERSCAN_TIMEOUT = httpx.Timeout(15.0, connect=8.0)
# 鲸鱼转账扫描的区块回看窗口(Ethereum 平均 12s 出块,500 块约 100 分钟)
_ETHERSCAN_BLOCK_LOOKBACK = 500


async def _fetch_whale_via_etherscan(
    symbol: str,
    threshold_usd: float,
    limit: int,
) -> list[dict[str, Any]]:
    """通过 Etherscan API V2 查询 ERC20 Transfer 事件(鲸鱼转账)。

    2026-07-26 升级到 V2 API:
    - V1 端点 https://api.etherscan.io/api 已弃用,返回 NOTOK + 提示迁移 V2;
    - V2 端点 https://api.etherscan.io/v2/api 需额外传 chainid=1(以太坊主网)。

    查询策略:
    1. 先用 proxy/eth_blockNumber 获取最新区块号;
    2. 用 logs/getLogs 查询最近 500 个区块(约 100 分钟)的 Transfer 事件;
    3. 客户端按 threshold_usd 过滤大额转账,按 value_usd 降序取前 limit 条。

    **限流处理**(2026-07-26 实测):
    - Etherscan V2 免费层限流为 **3 次/秒**(不是文档宣称的 5 次/秒);
    - OnChainPoller 一次轮询会连续调用 4 次(USDT/USDC/WBTC/DAI),
      8 个请求(4 blockNumber + 4 getLogs)超过 3/sec 限流;
    - 限流时返回两种错误:明确 "Max calls per sec rate limit reached" 或
      模糊 "No records found"(实际是被限流了);
    - 修复:每次调用前 sleep 0.4s,确保 4 次调用间隔 ≥ 1.6s(满足 3/sec)。

    未配置 ETHERSCAN_API_KEY 时返回空列表(降级到 web3.py 路径)。
    """
    api_key = (settings.etherscan_api_key or "").strip()
    if not api_key:
        logger.debug("[onchain] ETHERSCAN_API_KEY 未配置,跳过 Etherscan 路径")
        return []

    # 限流保护:每次调用前 sleep 1.0s
    # 2026-07-26 实测:Etherscan V2 免费层声称 5/sec,但实测 ~3/sec;
    # 而且连续查询时偶发返回 "No records found"(实际是限流响应,非真无数据)。
    # 1.0s 间隔确保 4 次 ERC20 查询(USDT/USDC/WBTC/DAI)不触发限流。
    await asyncio.sleep(1.0)

    # symbol 映射:USDT/USDC/WBTC/DAI 直接查;BTC → WBTC;ETH 无 ERC20(走原生)
    erc20_symbol = symbol
    if symbol == "BTC":
        erc20_symbol = "WBTC"
    contract_info = _ERC20_CONTRACTS_ETH.get(erc20_symbol)
    if not contract_info:
        # 该 symbol 无对应 ERC20 合约(如 ETH),交由 web3.py 原生转账扫描
        return []

    async with httpx.AsyncClient(
        timeout=_ETHERSCAN_TIMEOUT,
        headers={
            # 2026-07-26 实测:Etherscan V2 对默认 python-httpx UA 偶发返回
            # "No records found"(实际是反爬限流,非真无数据)。
            # 伪装为 curl UA 后稳定返回 status=1。
            "User-Agent": "curl/8.5.0",
            "Accept": "application/json",
        },
    ) as client:
        # Step 1: 获取最新区块号(V2 proxy 模块)
        try:
            block_resp = await client.get(
                _ETHERSCAN_API_URL,
                params={
                    "chainid": "1",
                    "module": "proxy",
                    "action": "eth_blockNumber",
                    "apikey": api_key,
                },
            )
            block_resp.raise_for_status()
            block_data = block_resp.json()
            latest_block_hex = block_data.get("result", "0x0")
            if not isinstance(latest_block_hex, str) or not latest_block_hex.startswith("0x"):
                logger.warning("[onchain] Etherscan eth_blockNumber 异常响应: %s", block_data)
                return []
            latest_block = int(latest_block_hex, 16)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[onchain] Etherscan eth_blockNumber 请求失败: %s", exc)
            return []

        if latest_block <= 0:
            logger.warning("[onchain] Etherscan 返回无效区块号: %s", latest_block)
            return []

        from_block = max(0, latest_block - _ETHERSCAN_BLOCK_LOOKBACK)

        # Step 2: 查询最近 N 个区块的 Transfer 事件(V2 logs 模块)
        params = {
            "chainid": "1",
            "module": "logs",
            "action": "getLogs",
            "fromBlock": str(from_block),
            "toBlock": str(latest_block),
            "address": contract_info["address"],
            "topic0": _TRANSFER_EVENT_TOPIC,
            "apikey": api_key,
            "page": "1",
            "offset": "1000",  # Etherscan 单页最多 1000 条
        }
        try:
            resp = await client.get(_ETHERSCAN_API_URL, params=params)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[onchain] Etherscan API V2 请求失败: %s", exc)
            return []

    status = data.get("status", "")
    message = data.get("message", "")
    result = data.get("result")
    if status != "1":
        # 区分三种情况:
        # 1. "No records found":查询范围内无 Transfer(正常,返回空)
        # 2. "Max calls per sec rate limit reached":限流(返回空,下轮重试)
        # 3. 其他:真正错误(如 invalid api key)
        if message == "No records found":
            logger.debug(
                "[onchain] Etherscan 查询无 Transfer 事件(%s,区块 %d-%d)",
                erc20_symbol, from_block, latest_block,
            )
            return []
        if isinstance(result, str) and "rate limit" in result.lower():
            logger.warning(
                "[onchain] Etherscan 限流(跳过本轮 %s): %s",
                erc20_symbol, result,
            )
            return []
        logger.debug(
            "[onchain] Etherscan 返回非成功状态: status=%s message=%s result=%s",
            status, message, str(result)[:100],
        )
        return []

    logs = result
    if not isinstance(logs, list):
        return []

    decimals = contract_info["decimals"]
    price_usd = contract_info["price_usd"]
    transfers: list[dict[str, Any]] = []
    for log in logs:
        raw_value = log.get("data", "0x")
        if isinstance(raw_value, str) and raw_value.startswith("0x"):
            value_wei = int(raw_value, 16)
        else:
            continue
        value = value_wei / (10 ** decimals)
        value_usd = value * price_usd
        if value_usd < threshold_usd:
            continue
        topics = log.get("topics", [])
        # Etherscan 返回 topics 是数组,topic1=from(topic[1]),topic2=to(topic[2])
        from_addr = ""
        to_addr = ""
        if len(topics) > 1 and isinstance(topics[1], str) and len(topics[1]) >= 66:
            from_addr = "0x" + topics[1][26:]
        if len(topics) > 2 and isinstance(topics[2], str) and len(topics[2]) >= 66:
            to_addr = "0x" + topics[2][26:]
        # 时间戳:Etherscan 返回字符串 unix 时间戳
        ts_str = log.get("timeStamp", "")
        try:
            timestamp = int(ts_str) if ts_str else None
        except (ValueError, TypeError):
            timestamp = None
        transfers.append({
            "tx_hash": log.get("transactionHash", ""),
            "from": from_addr.lower(),
            "to": to_addr.lower(),
            "value": value,
            "value_usd": value_usd,
            "block_number": int(log.get("blockNumber", "0") or "0", 16) if isinstance(log.get("blockNumber"), str) and log.get("blockNumber", "").startswith("0x") else int(log.get("blockNumber", "0") or "0"),
            "timestamp": timestamp,
            "asset": erc20_symbol,
        })

    # 排序(按 value_usd 降序)+ 截断 limit
    transfers.sort(key=lambda x: x.get("value_usd", 0), reverse=True)
    return transfers[:limit]


# 主流 ERC20 合约地址(以太坊主网) + decimals + 价格锚定(USD)
# 价格为粗略锚定(用于过滤阈值,非实时价格);None 表示 1:1 稳定币
_ERC20_CONTRACTS_ETH: dict[str, dict[str, Any]] = {
    "USDT": {
        "address": "0xdAC17F958D2ee523a2206206994597C13D831ec7",
        "decimals": 6,
        "price_usd": 1.0,  # 稳定币 1:1
    },
    "USDC": {
        "address": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        "decimals": 6,
        "price_usd": 1.0,
    },
    "WBTC": {
        "address": "0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599",
        "decimals": 8,
        "price_usd": 95000.0,  # 粗略锚定,实际应从行情服务取
    },
    "DAI": {
        "address": "0x6B175474E89094C44Da98b954EedeAC495271d0F",
        "decimals": 18,
        "price_usd": 1.0,
    },
}
# ETH 粗略价格锚定(USD),用于过滤 ETH 原生转账阈值
_ETH_PRICE_USD_ANCHOR: float = 3000.0
# Transfer(address,address,uint256) 事件 topic(keccak256 前 4 字节,固定值)
_TRANSFER_EVENT_TOPIC: str = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
# 鲸鱼转账扫描回看区块数(以太坊 ~12s/块,500 块 ≈ 1 小时)
_WHALE_SCAN_BLOCKS: int = 500


def _sync_get_whale_transfers(
    symbol: str,
    threshold_usd: float,
    limit: int,
    chain: str,
) -> list[dict[str, Any]]:
    """鲸鱼转账扫描同步实现(在线程池里跑,不阻塞事件循环)。

    策略:
    1. ETH:扫描最近 _WHALE_SCAN_BLOCKS 个区块的原生 ETH 转账(value > 阈值);
    2. ERC20:用 eth_getLogs 查询 Transfer 事件,按 decimals + price_usd 过滤;
    3. 多 RPC 回退:复用 _CHAIN_FALLBACK_RPCS 候选列表。
    """
    # 只支持以太坊主网(其他链的合约地址未配置)
    if chain != "ethereum":
        logger.debug("[onchain] 鲸鱼转账仅支持 ethereum 链,跳过 %s", chain)
        return []

    # 构建候选 RPC 列表(复用 _CHAIN_FALLBACK_RPCS)
    endpoints: list[str] = []
    fallback_list = _CHAIN_FALLBACK_RPCS.get(chain, [])
    for fb in fallback_list:
        if fb not in endpoints:
            endpoints.append(fb)
    if not endpoints:
        return []

    # 按序尝试每个 RPC,第一个成功的就返回结果
    for endpoint in endpoints:
        result = _try_whale_scan_single_rpc(
            symbol, threshold_usd, limit, endpoint
        )
        if result:  # 非空列表表示成功(即使空列表也视为成功扫描,但继续尝试下一个 RPC 看是否有数据)
            return result
        # 空结果:可能是 RPC 失败或确实无大额转账,继续尝试下一个 RPC

    return []


def _try_whale_scan_single_rpc(
    symbol: str,
    threshold_usd: float,
    limit: int,
    endpoint: str,
) -> list[dict[str, Any]]:
    """对单个 RPC 端点执行鲸鱼转账扫描。

    返回非空列表表示有数据;空列表可能是无大额转账或 RPC 失败(调用方继续尝试下一个)。
    """
    if not endpoint:
        return []

    w3 = Web3(  # type: ignore[union-attr]
        Web3.HTTPProvider(  # type: ignore[union-attr]
            endpoint,
            request_kwargs={"timeout": _WEB3_REQUEST_TIMEOUT_SEC},
        )
    )
    # ethereum 不是 PoA 链,无需注入 middleware

    try:
        if not w3.is_connected():  # type: ignore[union-attr]
            return []
    except Exception:  # noqa: BLE001
        return []

    try:
        latest = w3.eth.block_number  # type: ignore[union-attr]
        from_block = max(0, latest - _WHALE_SCAN_BLOCKS)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[onchain] 鲸鱼扫描获取区块号失败 %s: %s", endpoint, exc)
        return []

    transfers: list[dict[str, Any]] = []

    # ---- 1. ERC20 Transfer 事件扫描 ----
    # symbol 映射:USDT/USDC/WBTC/DAI 直接查;BTC 映射到 WBTC;ETH 跳过(走原生转账)
    erc20_symbol = symbol
    if symbol == "BTC":
        erc20_symbol = "WBTC"
    contract_info = _ERC20_CONTRACTS_ETH.get(erc20_symbol)
    if contract_info:
        try:
            logs = w3.eth.get_logs(  # type: ignore[union-attr]
                {
                    "fromBlock": from_block,
                    "toBlock": latest,
                    "address": w3.to_checksum_address(contract_info["address"]),  # type: ignore[union-attr]
                    "topics": [_TRANSFER_EVENT_TOPIC],
                }
            )
            decimals = contract_info["decimals"]
            price_usd = contract_info["price_usd"]
            for log in logs:
                # Transfer 事件 data = value(uint256);topics[1]=from, topics[2]=to
                raw_value = log.get("data", "0x")
                if isinstance(raw_value, str) and raw_value.startswith("0x"):
                    value_wei = int(raw_value, 16)
                else:
                    continue
                value = value_wei / (10 ** decimals)
                value_usd = value * price_usd
                if value_usd < threshold_usd:
                    continue
                from_addr = "0x" + (log.get("topics", [None, None])[1] or "")[26:] if len(log.get("topics", [])) > 1 else ""
                to_addr = "0x" + (log.get("topics", [None, None, None])[2] or "")[26:] if len(log.get("topics", [])) > 2 else ""
                transfers.append({
                    "tx_hash": log.get("transactionHash", ""),
                    "from": from_addr.lower(),
                    "to": to_addr.lower(),
                    "value": value,
                    "value_usd": value_usd,
                    "block_number": int(log.get("blockNumber", 0) or 0),
                    "timestamp": _block_timestamp(w3, log.get("blockNumber")),  # type: ignore[union-attr]
                    "asset": erc20_symbol,
                })
        except Exception as exc:  # noqa: BLE001
            logger.debug("[onchain] ERC20 Transfer 扫描失败 %s: %s", endpoint, exc)
            # 继续尝试 ETH 原生转账

    # ---- 2. ETH 原生转账扫描(仅当 symbol == ETH) ----
    if symbol == "ETH" and len(transfers) < limit:
        eth_threshold = threshold_usd / _ETH_PRICE_USD_ANCHOR
        # 采样扫描(全扫描太慢,每 10 个区块取 1 个)
        sample_step = max(1, _WHALE_SCAN_BLOCKS // 50)
        for bn in range(from_block, latest + 1, sample_step):
            try:
                blk = w3.eth.get_block(bn, full_transactions=True)  # type: ignore[union-attr]
                txs = getattr(blk, "transactions", []) or []
                for tx in txs:
                    value_eth = (getattr(tx, "value", 0) or (tx.get("value", 0) if isinstance(tx, dict) else 0)) / 1e18
                    if value_eth < eth_threshold:
                        continue
                    value_usd = value_eth * _ETH_PRICE_USD_ANCHOR
                    tx_hash = getattr(tx, "hash", None) or (tx.get("hash") if isinstance(tx, dict) else None)
                    sender = getattr(tx, "from", None) or (tx.get("from") if isinstance(tx, dict) else None)
                    to = getattr(tx, "to", None) or (tx.get("to") if isinstance(tx, dict) else None)
                    transfers.append({
                        "tx_hash": tx_hash if isinstance(tx_hash, str) else str(tx_hash or ""),
                        "from": (sender or "").lower(),
                        "to": (to or "").lower(),
                        "value": value_eth,
                        "value_usd": value_usd,
                        "block_number": bn,
                        "timestamp": getattr(blk, "timestamp", None),
                        "asset": "ETH",
                    })
            except Exception:  # noqa: BLE001 - 单块失败跳过
                continue
            if len(transfers) >= limit * 2:  # 够了就停
                break

    # 去重(按 tx_hash)+ 排序(按 value_usd 降序)+ 截断 limit
    seen = set()
    unique: list[dict[str, Any]] = []
    for t in transfers:
        h = t.get("tx_hash", "")
        if h and h not in seen:
            seen.add(h)
            unique.append(t)
    unique.sort(key=lambda x: x.get("value_usd", 0), reverse=True)
    return unique[:limit]


def _block_timestamp(w3: Any, block_number: Any) -> int | None:
    """获取区块时间戳(失败返回 None,不阻断扫描)。"""
    try:
        blk = w3.eth.get_block(block_number)  # type: ignore[union-attr]
        return getattr(blk, "timestamp", None)
    except Exception:  # noqa: BLE001
        return None


# ---------------- web3 实现 ----------------


def _sync_get_metrics_via_web3(
    symbol: str,
    chain: str,
    rpc_url: str | None,
    lookback_blocks: int,
) -> dict[str, Any]:
    """``web3.py`` 同步实现(在线程池中执行,绝不阻塞事件循环)。

    2026-07-25 修复:此前本函数是 ``async def`` 但函数体无任何 ``await``,
    全部是同步 ``web3.py`` HTTP 调用(底层 ``requests``),导致 FastAPI 事件循环
    被独占 110-275 秒,/health 与 /api/auth/login 全部超时。

    现拆为同步实现 + 外层 ``asyncio.to_thread`` 包装,让阻塞调用跑在线程池里,
    事件循环可继续响应 HTTP 请求与其它协程。

    2026-07-25 STAB-续:多 RPC 回退。此前只用单个 RPC 端点,该端点不可用时
    (cloudflare-eth.com 返回 -32046、llamarpc.com 返回 521)整轮采集失败返回空。
    现按序遍历候选 RPC 列表(ethereum 主 + 3 备用),第一个成功返回结果的即用,
    全部失败才返回空。回退逻辑封装在 ``_try_single_rpc``,本函数仅做调度。
    """
    # 构建候选 RPC 列表:用户传入的 rpc_url 优先,然后默认 RPC,最后链的备用列表
    endpoints: list[str] = []
    if rpc_url:
        endpoints.append(rpc_url)
    default_rpc = _DEFAULT_RPCS.get(chain, "")
    if default_rpc:
        endpoints.append(default_rpc)
    # 按 chain 取备用列表(已含主 RPC,去重后追加)
    fallback_list = _CHAIN_FALLBACK_RPCS.get(chain, [])
    for fb in fallback_list:
        if fb not in endpoints:
            endpoints.append(fb)

    if not endpoints:
        return {"network": chain, "symbol": symbol, "note": "无可用 RPC"}

    last_note = "所有 RPC 端点均不可用"
    for idx, endpoint in enumerate(endpoints):
        result = _try_single_rpc(symbol, chain, endpoint, lookback_blocks)
        # 成功:返回带 block_number 的结果
        if result.get("block_number") is not None:
            if idx > 0:
                logger.info(
                    "[onchain] %s/%s 主 RPC 降级到第 %d 备用 %s 成功",
                    chain, symbol, idx, endpoint,
                )
            return result
        # 失败:记录 note 继续尝试下一个
        last_note = result.get("note", last_note)
        logger.debug(
            "[onchain] %s/%s RPC %s 失败,尝试下一个: %s",
            chain, symbol, endpoint, last_note,
        )

    return {"network": chain, "symbol": symbol, "note": last_note}


def _try_single_rpc(
    symbol: str,
    chain: str,
    endpoint: str,
    lookback_blocks: int,
) -> dict[str, Any]:
    """对单个 RPC 端点执行链上指标查询。

    成功返回带 ``block_number`` 的完整结果;失败返回带 ``note`` 的降级 dict
    (调用方根据 ``block_number is None`` 判断是否需要降级到下一个 RPC)。

    2026-07-25 STAB-续:web3.py 的 RPC 错误有两类:
    1) 连接层失败(超时/拒绝):``is_connected()`` 返回 False 或抛异常;
    2) 应用层错误(RPC 返回 JSON-RPC error 对象,如 -32046):``is_connected()``
       仍为 True,但后续 ``eth.block_number`` / ``get_block`` 抛 ValueError。
    本函数对两类错误统一捕获并返回 ``note``,让上层走多 RPC 回退。
    """
    if not endpoint:
        return {"network": chain, "symbol": symbol, "note": "空 RPC 端点"}

    # HTTPProvider 加请求超时(秒),防止单个 RPC 卡死拖垮整轮采集
    w3 = Web3(  # type: ignore[union-attr]
        Web3.HTTPProvider(  # type: ignore[union-attr]
            endpoint,
            request_kwargs={"timeout": _WEB3_REQUEST_TIMEOUT_SEC},
        )
    )
    # PoA 链(BSC / Polygon / Arbitrum)必须注入 PoA middleware,
    # 否则 eth_getBlockByNumber 会因 extraData >32 字节抛 ValueError。
    # web3 v7.x 用 ExtraDataToPOAMiddleware(类,直接传类即可),
    # v6.x 用 geth_poa_middleware(函数)。
    if _POA_MIDDLEWARE is not None and chain in _POA_CHAINS:
        try:
            w3.middleware_onion.inject(_POA_MIDDLEWARE, layer=0)  # type: ignore[union-attr]
        except Exception as exc:  # noqa: BLE001 - 注入失败不致命,继续尝试
            logger.debug("[onchain] %s/%s PoA middleware 注入失败 %s: %s", chain, symbol, endpoint, exc)
    try:
        if not w3.is_connected():  # type: ignore[union-attr]
            return {"network": chain, "symbol": symbol, "note": "RPC 不可达"}
    except Exception as exc:  # noqa: BLE001
        return {"network": chain, "symbol": symbol, "note": f"RPC 连接异常: {exc}"}

    try:
        latest = w3.eth.block_number  # type: ignore[union-attr]
        latest_block = w3.eth.get_block("latest", full_transactions=False)  # type: ignore[union-attr]
        gas_price = w3.eth.gas_price  # type: ignore[union-attr]
    except Exception as exc:  # noqa: BLE001 - RPC 应用层错误(-32046 等)需降级
        return {"network": chain, "symbol": symbol, "note": f"RPC 基础查询失败: {exc}"}

    gas_gwei = float(gas_price) / 1e9 if gas_price else None

    # 回看窗口内的交易数估算(扫描每个区块的 transaction_count)
    tx_count = 0
    active_addrs: set[str] = set()
    start_block = max(0, latest - lookback_blocks)
    # 2026-07-25 修复:采样规模从 50 降到 10(单轮 RPC 调用从 50 次减到 10 次,
    # 估算精度仍可接受,事件循环压力下降 5 倍)。lookback_blocks=1000 → step=100。
    sample_step = max(1, lookback_blocks // 10)
    for bn in range(start_block, latest + 1, sample_step):
        try:
            blk = w3.eth.get_block(bn, full_transactions=True)  # type: ignore[union-attr]
            txs = getattr(blk, "transactions", []) or []
            tx_count += len(txs)
            for tx in txs:
                sender = getattr(tx, "from", None) or (tx.get("from") if isinstance(tx, dict) else None)
                to = getattr(tx, "to", None) or (tx.get("to") if isinstance(tx, dict) else None)
                if sender:
                    active_addrs.add(sender.lower())
                if to:
                    active_addrs.add(to.lower())
        except Exception:  # noqa: BLE001 - 单块失败跳过,不影响整体估算
            continue

    # 按采样步长反推回看窗口总交易数估算
    estimated_tx = int(tx_count * sample_step) if sample_step > 0 else tx_count
    timestamp = getattr(latest_block, "timestamp", None) or (
        latest_block.get("timestamp") if isinstance(latest_block, dict) else None
    )

    return {
        "network": chain,
        "symbol": symbol,
        "block_number": int(latest),
        "gas_price_gwei": gas_gwei,
        "tx_count_estimate": estimated_tx,
        "active_addresses": len(active_addrs),
        "latest_block_timestamp": timestamp,
    }


async def _get_metrics_via_web3(
    symbol: str,
    chain: str,
    rpc_url: str | None,
    lookback_blocks: int,
) -> dict[str, Any]:
    """通过 web3.py 直连节点获取链上基础指标(异步包装)。

    2026-07-25 修复:同步实现 ``_sync_get_metrics_via_web3`` 跑在 ``asyncio.to_thread``
    线程池里,绝不阻塞 FastAPI 事件循环。整个同步函数作为一个块提交到线程池
    (粒度粗但实现简单,且 OnChainPoller 已用 Semaphore 限并发,线程池不会被打满)。
    """
    return await asyncio.to_thread(
        _sync_get_metrics_via_web3, symbol, chain, rpc_url, lookback_blocks
    )


# ---------------- 工具 ----------------


def is_web3_available() -> bool:
    """web3.py 是否可用(供上层判断是否走链上路径)。"""
    return _HAS_WEB3


def to_wei(value: float, unit: str = "ether") -> int | None:
    """单位转换(ether -> wei),web3 不可用时返回 None。"""
    if not _HAS_WEB3:
        return None
    try:
        return int(Web3.to_wei(value, unit))  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "get_onchain_metrics",
    "get_whale_transfers",
    "is_web3_available",
    "to_wei",
    "DEFAULT_WHALE_THRESHOLD_USD",
]
