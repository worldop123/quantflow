"""推理模型生成策略:用 DeepSeek-Pro 根据自然语言生成 Python 策略代码,
经 AST 校验 + 回测验证后注册为插件。

流程:
- ``generate_strategy_code``:调用 DeepSeek-Pro(CORE_ANALYSIS 任务)生成策略源码,
  去除可能的 markdown 围栏后用 ``ast.parse`` 校验语法,失败抛 ``ValueError``;
- ``validate_strategy_with_backtest``:在隔离命名空间 ``exec`` 代码,提取 ``Generated*``
  类,拉取近 30 天 1h K 线做轻量事件驱动回测,返回 sharpe / max_drawdown;
- ``generate_and_register_strategy``:串联上述步骤,通过校验后写入
  ``ai/rules/generated_<8字符uuid>.py`` 并经 ``importlib`` 动态加载,注册到
  ``PluginManager`` 与 ``PluginRegistry``。

生成的策略类必须继承 ``ai.rules.base_strategy.BaseStrategy``,接口与内置策略插件
(grid / dca / trend / arbitrage / ai_adaptive)一致。
"""

from __future__ import annotations

import ast
import contextlib
import importlib
import importlib.util
import logging
import sys
import uuid
from pathlib import Path
from typing import Any

from ai.agents.model_router import ModelRouter, TaskType
from ai.rules.base_strategy import BaseStrategy

logger = logging.getLogger(__name__)

# 策略模板提示词(要求 LLM 输出严格符合 BaseStrategy 接口)
_STRATEGY_PROMPT_TEMPLATE = """你是量化交易策略工程师。基于以下需求生成一个 Python 策略类。

需求:{prompt}
{market_context}
要求:
1. 类名以 Generated 开头,继承 BaseStrategy (from ai.rules.base_strategy import BaseStrategy, StrategySignal)
2. 实现 async def initialize(self, config: dict[str, Any]) -> None
3. 实现 async def generate_signal(self, market_data: dict[str, Any], positions: Any) -> StrategySignal
4. 使用 self.hold_signal(symbol, reason) / self._make_signal(...) 工具方法
5. 仅输出 Python 代码,不要 markdown 包裹,不要解释文字
6. 代码必须可独立 import,无外部依赖 (仅 stdlib + 项目内已有模块)
"""

# Solo-016 S-8:TradingAgents 多智能体分析上下文(可选,提升策略生成的市场感知)
_MULTI_AGENT_CONTEXT_HEADER = "\n\n【TradingAgents 多智能体分析参考】(供生成策略时参考市场状态,不要在代码中硬编码这些数据):\n"

# 生成策略文件存放目录(backend/ai/rules/)
_RULES_DIR: Path = Path(__file__).resolve().parent / "rules"

# 回测参数
_BACKTEST_TIMEFRAME: str = "1h"
_BACKTEST_LIMIT: int = 720  # 近 30 天 1h K 线(30 * 24)
_BACKTEST_INITIAL_BALANCE: float = 1000.0
_BACKTEST_FEE_RATE: float = 0.0006
_BACKTEST_SLIPPAGE: float = 0.0005
_BACKTEST_POSITION_SIZE_PCT: float = 0.95

# 注册拒绝阈值
_MIN_SHARPE: float = 0.0
_MAX_DRAWDOWN: float = 0.5


async def generate_strategy_code(
    prompt: str,
    router: Any | None = None,
    *,
    use_multi_agent: bool = False,
    symbol: str = "BTC/USDT",
    exchange: str = "binance",
) -> str:
    """调用 DeepSeek-Pro 生成策略代码,AST 校验后返回源码字符串。

    Args:
        prompt: 自然语言策略需求描述。
        router: ``ModelRouter`` 实例;``None`` 时使用 ``ModelRouter()`` 单例。
        use_multi_agent: Solo-016 S-8,是否先用 TradingAgents 多智能体分析市场
            (分析师 + 多空辩论)并把结论作为上下文注入策略生成提示词。默认 False。
        symbol: 多智能体分析的目标交易对(仅 ``use_multi_agent=True`` 时用)。
        exchange: 多智能体分析的目标交易所。

    Returns:
        经 AST 校验通过的 Python 源码字符串。

    Raises:
        ValueError: LLM 返回空内容或代码语法校验失败(含错误行号)。
        RuntimeError: DeepSeek-Pro 调用失败(无 Key / 网络 / HTTP 错误)。
    """
    router_obj: ModelRouter = router if router is not None else ModelRouter()

    # Solo-016 S-8:可选——先用 TradingAgents 多智能体分析市场,把结论注入提示词
    market_context = ""
    if use_multi_agent:
        try:
            market_context = await _build_multi_agent_context(
                router_obj, symbol=symbol, exchange=exchange
            )
        except Exception as exc:  # noqa: BLE001 - 多智能体失败不阻断生成
            logger.warning(
                "[strategy_generator] TradingAgents 多智能体上下文构建失败,降级单 LLM 生成: %s",
                exc,
            )
            market_context = ""

    messages = [
        {
            "role": "system",
            "content": "你是量化交易策略工程师,只输出可执行 Python 代码,不要任何解释或 markdown 包裹。",
        },
        {
            "role": "user",
            "content": _STRATEGY_PROMPT_TEMPLATE.format(
                prompt=prompt, market_context=market_context
            ),
        },
    ]
    resp = await router_obj.call(TaskType.CORE_ANALYSIS, messages)
    if resp is None or not resp.content:
        raise ValueError("DeepSeek-Pro 返回空内容,无法生成策略代码")
    code = _strip_code_fence(resp.content)
    if not code.strip():
        raise ValueError("DeepSeek-Pro 返回内容为空(去围栏后)")
    _validate_syntax(code)
    return code


async def _build_multi_agent_context(
    router: ModelRouter,
    *,
    symbol: str = "BTC/USDT",
    exchange: str = "binance",
) -> str:
    """Solo-016 S-8:运行 TradingAgents 多智能体分析,返回注入策略生成提示词的上下文。

    流程:
    1. 构建 DecisionContext(K 线 + 技术指标 + 新闻 + 情绪);
    2. 调用 MultiAgentOrchestrator 运行分析师 + 多空辩论;
    3. 把分析师结论 + 辩论摘要 + 最终决策理由组装为上下文字符串。

    失败时返回空字符串(调用方降级为无上下文生成)。
    """
    from ai.agents.crypto_context import DecisionContext
    from ai.agents.orchestrator import MultiAgentOrchestrator, AgentRole
    from ai.rules.base_strategy import Kline
    from common.config import settings

    # 拉取近 7 天 1h K 线作为分析输入(轻量,避免过载)
    from ai.strategy_generator import _fetch_klines as _fetch  # type: ignore[import-untyped]

    klines_raw = await _fetch(exchange, symbol, _BACKTEST_TIMEFRAME, 168)
    if len(klines_raw) < 30:
        return ""  # 数据不足,跳过多智能体上下文

    klines = [
        Kline(
            open_time=int(k[0]),
            open=float(k[1]),
            high=float(k[2]),
            low=float(k[3]),
            close=float(k[4]),
            volume=float(k[5]),
        )
        for k in klines_raw
    ]

    context = DecisionContext(
        exchange=exchange,
        symbol=symbol,
        trade_type="spot",
        current_price=float(klines[-1].close),
        klines=klines,
    )

    # 用默认 DeepSeek 配置构建 orchestrator(分析师用 Pro,辩论用 Pro)
    from ai.agents.llm_provider import DeepSeekProvider

    pro_cfg = router._pro_cfg if hasattr(router, "_pro_cfg") else None  # noqa: SLF001
    provider = pro_cfg.provider if pro_cfg and pro_cfg.provider else DeepSeekProvider(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        default_model=settings.deepseek_pro_model,
    )
    model = settings.deepseek_pro_model

    orchestrator = MultiAgentOrchestrator(
        provider=provider,
        model=model,
        debate_rounds=1,  # 轻量:仅 1 轮辩论,避免过载
        enabled_roles={
            AgentRole.market_analyst,
            AgentRole.sentiment_analyst,
            AgentRole.bull_researcher,
            AgentRole.bear_researcher,
        },
        router=router,
    )

    decision = await orchestrator.run(context)

    # 组装上下文摘要(控制长度,避免提示词过长)
    parts = [_MULTI_AGENT_CONTEXT_HEADER]
    parts.append(f"- 目标交易对: {symbol} @ {exchange}")
    parts.append(f"- 当前价格: {context.current_price:.4f}")
    if decision:
        parts.append(f"- 多智能体最终决策: {decision.action} (side={decision.side})")
        if decision.reason:
            parts.append(f"- 决策理由: {decision.reason[:200]}")
        if decision.confidence is not None:
            parts.append(f"- 置信度: {decision.confidence:.2f}")
    # 分析师结论(从 agent_messages 提取)
    if hasattr(decision, "agent_messages") and decision.agent_messages:
        for msg in decision.agent_messages[:6]:
            role = msg.get("role", "") if isinstance(msg, dict) else ""
            content = msg.get("content", "") if isinstance(msg, dict) else str(msg)
            if content and len(content) > 20:
                parts.append(f"- {role}: {content[:150]}")
    return "\n".join(parts)[:2000]  # 控制 token


def _strip_code_fence(content: str) -> str:
    """去除 LLM 输出可能的 markdown 代码围栏(```python ... ```)。

    即使模型忽略了「不要 markdown 包裹」的要求也能容错提取纯代码。
    """
    text = content.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    # 去掉首行围栏(可能带 python 标记)
    lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _validate_syntax(code: str) -> None:
    """``ast.parse`` 校验代码语法,失败抛含错误行号的 ValueError。

    P0-C9:同时调用 ``_validate_safety`` 拦截危险 AST 节点,防止 LLM 生成的
    代码经 ``exec`` 执行时造成 RCE(远程代码执行)。
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise ValueError(
            f"生成的策略代码语法校验失败(行 {exc.lineno}:{exc.offset}): {exc.msg}"
        ) from exc
    _validate_safety(tree)


# P0-C9:LLM 生成代码安全校验。``exec`` 执行 AI 生成代码存在 RCE 风险,
# 必须在 exec 前用 AST 拦截所有可触发任意系统调用 / 文件 / 网络访问的节点。
# 设计原则:
# 1. **白名单优于黑名单**:策略代码只需要算术 / 比较 / 控制流 / 数据结构 / 调用
#    BaseStrategy 工具方法,不需要 import os/subprocess/sys 等;
# 2. **拒绝对象**:``__import__`` / ``eval`` / ``exec`` / ``compile`` / ``open``
#    / ``subprocess`` / ``os.system`` / ``socket`` 等;
# 3. **允许 import**:仅限 ``ai.rules.*`` / ``numpy`` / ``pandas`` / ``math``
#    / ``statistics`` / ``datetime`` 等量化策略所需安全模块;
# 4. **允许调用**:BaseStrategy 工具方法 + numpy/pandas 等白名单模块的函数。

# 允许 import 的顶层模块(白名单)。其他模块一律拒绝。
_ALLOWED_IMPORTS: frozenset[str] = frozenset({
    # 项目内策略相关
    "ai.rules.base_strategy",
    "ai.rules",
    # 量化计算
    "numpy",
    "pandas",
    "math",
    "statistics",
    "decimal",
    "datetime",
    "time",
    "collections",
    "itertools",
    "functools",
    "dataclasses",
    "typing",
    "enum",
    "abc",
})

# 禁止调用的内置函数 / 方法名(无论来自哪个对象)。
_FORBIDDEN_BUILTIN_CALLS: frozenset[str] = frozenset({
    "__import__",
    "eval",
    "exec",
    "compile",
    "open",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "vars",
    "getattr",  # 可绕过静态分析,禁止
    "setattr",
    "delattr",
    "__builtins__",
})

# 禁止直接引用的属性名(常见危险属性)。
_FORBIDDEN_ATTRS: frozenset[str] = frozenset({
    "__subclasses__",
    "__bases__",
    "__mro__",
    "__class__",
    "__globals__",
    "__builtins__",
    "__code__",
    "__func__",
    "__self__",
    "system",
    "popen",
    "fork",
    "spawn",
    "execvp",
    "execvpe",
    "kill",
    "remove",
    "unlink",
    "rmdir",
    "rename",
    "chmod",
    "chown",
})


def _validate_safety(tree: ast.AST) -> None:
    """P0-C9:遍历 AST 拦截危险节点,发现即 raise ValueError。

    校验规则:
    1. Import / ImportFrom:模块必须在 ``_ALLOWED_IMPORTS`` 白名单;
    2. Call:函数名 / 属性名不得在 ``_FORBIDDEN_BUILTIN_CALLS`` / ``_FORBIDDEN_ATTRS``;
    3. Attribute:属性名不得在 ``_FORBIDDEN_ATTRS``(防止 ``obj.__subclasses__`` 等逃逸);
    4. Name:变量名不得为 ``__builtins__`` / ``__import__``。
    """
    for node in ast.walk(tree):
        # 1. Import / ImportFrom:白名单校验
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                full = alias.name
                if full not in _ALLOWED_IMPORTS and top not in _ALLOWED_IMPORTS:
                    raise ValueError(
                        f"P0-C9:禁止 import 模块 {full!r}(行 {node.lineno});"
                        f"仅允许: {sorted(_ALLOWED_IMPORTS)}"
                    )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            top = mod.split(".")[0] if mod else ""
            if mod not in _ALLOWED_IMPORTS and top not in _ALLOWED_IMPORTS:
                raise ValueError(
                    f"P0-C9:禁止 from {mod!r} import(行 {node.lineno});"
                    f"仅允许: {sorted(_ALLOWED_IMPORTS)}"
                )

        # 2. Call:函数名 / 属性名校验
        elif isinstance(node, ast.Call):
            call_name = _get_call_name(node.func)
            if call_name in _FORBIDDEN_BUILTIN_CALLS or call_name in _FORBIDDEN_ATTRS:
                raise ValueError(
                    f"P0-C9:禁止调用 {call_name!r}(行 {node.lineno})—— RCE 风险"
                )

        # 3. Attribute:属性名校验(obj.__subclasses__ / obj.system 等)
        elif isinstance(node, ast.Attribute):
            if node.attr in _FORBIDDEN_ATTRS:
                raise ValueError(
                    f"P0-C9:禁止访问属性 .{node.attr}(行 {node.lineno})—— 逃逸风险"
                )

        # 4. Name:变量名校验
        elif isinstance(node, ast.Name):
            if node.id in _FORBIDDEN_BUILTIN_CALLS:
                raise ValueError(
                    f"P0-C9:禁止引用 {node.id!r}(行 {node.lineno})"
                )


def _get_call_name(func_node: ast.AST) -> str:
    """从 Call.func 提取可读函数名(Name -> id, Attribute -> attr)。"""
    if isinstance(func_node, ast.Name):
        return func_node.id
    if isinstance(func_node, ast.Attribute):
        return func_node.attr
    return ""


async def validate_strategy_with_backtest(
    code: str, symbol: str = "BTC/USDT", exchange: str = "binance"
) -> dict[str, Any]:
    """对生成的策略代码进行轻量回测验证。

    流程:
    1. 在隔离命名空间 ``exec`` 代码,提取首个 ``Generated*`` 类(BaseStrategy 子类);
    2. 实例化并调用 ``initialize({})`` / ``start()``;
    3. 拉取近 30 天 1h K 线(优先 TimescaleDB,失败回退 CCXT);
    4. 事件驱动回测:逐根 K 线调用 ``generate_signal``,模拟开平仓;
    5. 用 ``ai.rl.gym_env.compute_performance_metrics`` 计算 sharpe / max_drawdown。

    Returns:
        ``{"valid": bool, "sharpe": float|None, "max_drawdown": float|None,
           "total_return": float|None, "trade_count": int, "error": str|None}``
    """
    result: dict[str, Any] = {
        "valid": False,
        "sharpe": None,
        "max_drawdown": None,
        "total_return": None,
        "trade_count": 0,
        "error": None,
    }
    try:
        strategy_cls = _extract_generated_class(code)
        strategy = strategy_cls()
        await strategy.initialize({})
        await strategy.start()

        klines = await _fetch_klines(exchange, symbol, _BACKTEST_TIMEFRAME, _BACKTEST_LIMIT)
        if len(klines) < 2:
            raise ValueError(
                f"K 线数据不足({len(klines)} 根),无法回测 {symbol} {exchange}"
            )

        metrics = await _run_backtest(strategy, klines, symbol, _BACKTEST_TIMEFRAME)
        result["sharpe"] = metrics["sharpe"]
        result["max_drawdown"] = metrics["max_drawdown"]
        result["total_return"] = metrics["total_return"]
        result["trade_count"] = metrics["trade_count"]
        result["valid"] = True
        with contextlib.suppress(Exception):
            await strategy.stop()
        return result
    except Exception as exc:
        result["error"] = str(exc)
        logger.warning("[strategy_generator] 回测验证失败: %s", exc)
        return result


def _extract_generated_class(code: str) -> type[BaseStrategy]:
    """在隔离命名空间 exec 代码并返回首个 ``Generated*`` 类(BaseStrategy 子类)。

    P0-C9:执行前必须已通过 ``_validate_syntax`` -> ``_validate_safety`` AST 校验。
    命名空间使用受限 ``__builtins__``(移除 ``__import__`` / ``open`` / ``exec``
    / ``eval`` / ``compile`` 等),即使 AST 校验被绕过也提供纵深防御。

    Raises:
        ValueError: 代码无 ``Generated*`` 类或该类未继承 BaseStrategy。
    """
    # 受限 builtins:仅保留策略代码所需的安全函数
    import builtins as _builtins

    _SAFE_BUILTINS = {
        k: v for k, v in vars(_builtins).items()
        if k not in _FORBIDDEN_BUILTIN_CALLS
    }
    _SAFE_BUILTINS["__builtins__"] = _SAFE_BUILTINS  # 递归引用自身,屏蔽真实 __builtins__

    namespace: dict[str, Any] = {
        "__name__": "generated_strategy_ns",
        "__builtins__": _SAFE_BUILTINS,
    }
    exec(code, namespace)  # 生成代码需 exec 加载,已通过 AST 校验 + 受限 builtins
    candidates: list[type[BaseStrategy]] = []
    for attr_name, attr_val in namespace.items():
        if not isinstance(attr_val, type):
            continue
        if not attr_name.startswith("Generated"):
            continue
        if not issubclass(attr_val, BaseStrategy):
            continue
        candidates.append(attr_val)
    if not candidates:
        raise ValueError(
            "生成的代码未找到以 Generated 开头且继承 BaseStrategy 的策略类"
        )
    return candidates[0]


async def _fetch_klines(
    exchange: str, symbol: str, timeframe: str, limit: int
) -> list[list[float]]:
    """拉取历史 K 线:优先 TimescaleDB,无数据时回退 CCXT。

    返回 ``[[ts, o, h, l, c, v], ...]``(按时间正序)。
    """
    from ai.rl.gym_env import fetch_klines_from_ccxt, load_klines_from_db

    klines = await load_klines_from_db(exchange, symbol, timeframe, limit)
    if len(klines) >= 2:
        return klines
    # DB 无数据,回退 CCXT(交易所 id 与 exchange 名一致,如 binance)
    return await fetch_klines_from_ccxt(
        exchange_id=exchange, symbol=symbol, timeframe=timeframe, limit=limit
    )


async def _run_backtest(
    strategy: BaseStrategy,
    klines: list[list[float]],
    symbol: str,
    timeframe: str,
) -> dict[str, float | int]:
    """事件驱动回测:逐根 K 线调用 ``generate_signal``,模拟开平仓并计算绩效。

    回测逻辑(与 ``SimpleBacktestPlugin`` 对齐,多头 only):
    - 无仓位且 ``buy`` -> 按仓位比例开多(含滑点 + 手续费);
    - 有仓位且 ``sell`` / ``close`` -> 全平(含滑点 + 手续费);
    - 净值 = 现金 + 持仓 * 当前收盘价;
    - 回测结束仍持仓则按末根收盘价估值平仓。
    """
    from ai.rl.gym_env import compute_performance_metrics

    cash = _BACKTEST_INITIAL_BALANCE
    position_amount = 0.0
    entry_price = 0.0
    net_curve: list[float] = []
    trade_count = 0

    for i, kline in enumerate(klines):
        if len(kline) < 5:
            continue
        close = float(kline[4])
        if close <= 0:
            net_curve.append(cash + position_amount * entry_price)
            continue

        # 构造 market_data 切片(截至当前 K 线,避免未来函数)
        market_data = {
            "tickers": {symbol: {"last": close, "bid": close, "ask": close}},
            "klines": {symbol: {timeframe: klines[: i + 1]}},
        }
        action = "hold"
        try:
            signal = await strategy.generate_signal(market_data, [])
            action = getattr(signal, "action", "hold")
        except Exception as exc:  # 单根信号失败不阻断回测
            logger.debug("[strategy_generator] generate_signal @ %d 异常: %s", i, exc)
            action = "hold"

        if action == "buy" and position_amount == 0:
            buy_price = close * (1.0 + _BACKTEST_SLIPPAGE)
            spend = cash * _BACKTEST_POSITION_SIZE_PCT
            amount = spend / buy_price if buy_price > 0 else 0.0
            fee = spend * _BACKTEST_FEE_RATE
            cash -= spend + fee
            position_amount = amount
            entry_price = buy_price
            trade_count += 1
        elif action in ("sell", "close") and position_amount > 0:
            sell_price = close * (1.0 - _BACKTEST_SLIPPAGE)
            proceeds = position_amount * sell_price
            fee = proceeds * _BACKTEST_FEE_RATE
            cash += proceeds - fee
            position_amount = 0.0
            entry_price = 0.0
            trade_count += 1

        net_curve.append(cash + position_amount * close)

    # 收尾:仍持仓按末根收盘价估值
    if position_amount > 0 and net_curve:
        last_close = float(klines[-1][4]) if len(klines[-1]) >= 5 else 0.0
        if last_close > 0:
            cash += position_amount * last_close
            position_amount = 0.0
            net_curve[-1] = cash

    metrics = compute_performance_metrics(net_curve, _BACKTEST_INITIAL_BALANCE)
    metrics["trade_count"] = trade_count
    return metrics


async def generate_and_register_strategy(
    prompt: str, router: Any | None = None
) -> dict[str, Any]:
    """完整流程:生成代码 -> AST 校验 -> 回测验证 -> 注册到插件管理器。

    Returns:
        ``{"success": bool, "plugin_name": str|None, "code": str,
           "backtest": dict, "error": str|None}``
    """
    result: dict[str, Any] = {
        "success": False,
        "plugin_name": None,
        "code": "",
        "backtest": {},
        "error": None,
    }

    # 1. 生成代码(含 AST 校验)
    try:
        code = await generate_strategy_code(prompt, router)
    except (ValueError, RuntimeError) as exc:
        result["error"] = str(exc)
        logger.warning("[strategy_generator] 生成策略代码失败: %s", exc)
        return result
    result["code"] = code

    # 2. 回测验证
    backtest = await validate_strategy_with_backtest(code)
    result["backtest"] = backtest
    if not backtest.get("valid"):
        result["error"] = f"回测验证失败: {backtest.get('error')}"
        return result

    # 3. 绩效门槛:sharpe < 0 或 max_drawdown > 0.5 拒绝
    sharpe = float(backtest.get("sharpe") or 0.0)
    max_dd = float(backtest.get("max_drawdown") or 0.0)
    if sharpe < _MIN_SHARPE:
        result["error"] = f"绩效不达标:sharpe {sharpe:.3f} < {_MIN_SHARPE}"
        return result
    if max_dd > _MAX_DRAWDOWN:
        result["error"] = f"绩效不达标:max_drawdown {max_dd:.3f} > {_MAX_DRAWDOWN}"
        return result

    # 4. 写入临时模块文件 + 动态加载 + 注册
    try:
        plugin_name = await _persist_and_register(code)
    except Exception as exc:
        result["error"] = f"注册插件失败: {exc}"
        logger.exception("[strategy_generator] 注册生成策略失败: %s", exc)
        return result
    result["plugin_name"] = plugin_name
    result["success"] = True
    logger.info(
        "[strategy_generator] 策略生成并注册成功: %s (sharpe=%.3f, max_dd=%.3f)",
        plugin_name, sharpe, max_dd,
    )
    return result


async def _persist_and_register(code: str) -> str:
    """将策略代码写入 ``ai/rules/generated_<8字符uuid>.py``,动态加载并注册到
    ``PluginManager`` + ``PluginRegistry``。

    Returns:
        注册成功的插件名(metadata.name)。

    Raises:
        ValueError: 文件写入或模块加载失败 / 未找到 Generated 类 / metadata 缺失。
    """
    from plugins.manager import PluginManager
    from plugins.registry import PluginRegistry

    _RULES_DIR.mkdir(parents=True, exist_ok=True)
    short_uuid = uuid.uuid4().hex[:8]
    module_file = _RULES_DIR / f"generated_{short_uuid}.py"
    module_name = f"ai.rules.generated_{short_uuid}"

    # 文件头部补一行模块 docstring,便于排查来源
    file_content = f'"""自动生成的策略插件(module {module_name})。\n\n由 ai.strategy_generator 通过 DeepSeek-Pro 生成,经 AST 校验 + 回测验证后注册。\n"""\n' + code + "\n"
    module_file.write_text(file_content, encoding="utf-8")

    # 动态加载模块(优先用标准 import 路径,失败则按文件路径加载)
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        # 2026-07-26 BUG:此前静默吞错,主路径失败原因丢失。降级到 spec_from_file
        # 时记录 debug 日志,便于排查"为何主 import 失败"(常见:模块名不在 sys.path)。
        logger.debug(
            "[strategy_generator] import_module(%s) 失败,降级 spec_from_file: %s",
            module_name,
            exc,
        )
        spec = importlib.util.spec_from_file_location(module_name, str(module_file))
        if spec is None or spec.loader is None:
            raise ValueError(f"无法为 {module_file} 创建模块 spec") from None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)  # 生成代码加载,已通过 AST 校验

    strategy_cls = _find_first_generated_class(module)
    manager = PluginManager.get_instance()
    ok = manager.register(strategy_cls)
    if not ok:
        raise ValueError("PluginManager.register 返回 False(可能 metadata 缺失)")

    meta = strategy_cls.metadata
    PluginRegistry.get_instance().register_metadata(meta, source="generated")
    logger.info(
        "[strategy_generator] 已写入 %s 并注册插件 %s", module_file, meta.name
    )
    return meta.name


def _find_first_generated_class(module: Any) -> type[BaseStrategy]:
    """从已加载模块中查找首个 ``Generated*`` 且继承 BaseStrategy 的类。

    Raises:
        ValueError: 未找到符合条件的类。
    """
    for attr_name in dir(module):
        if not attr_name.startswith("Generated"):
            continue
        attr_val = getattr(module, attr_name)
        if isinstance(attr_val, type) and issubclass(attr_val, BaseStrategy):
            return attr_val
    raise ValueError(
        f"模块 {module.__name__} 未找到以 Generated 开头且继承 BaseStrategy 的策略类"
    )


__all__ = [
    "generate_and_register_strategy",
    "generate_strategy_code",
    "validate_strategy_with_backtest",
]
