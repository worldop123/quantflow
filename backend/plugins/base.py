"""插件基类与接口定义。

定义插件总线的核心抽象:

- ``PluginType``:插件分类枚举(12 类:connector / strategy / ai_engine /
  risk_rule / data_source / notifier / data_cleaner / indicator /
  backtest_engine / optimizer / theme / ui_component),覆盖系统所有可扩展维度。
  其中 theme / ui_component 为前端插件,后端仅在枚举中声明,不提供基类。
- ``PluginMetadata``:插件元信息 dataclass,含名称、版本、类型、作者、依赖与
  配置 schema。
- ``PluginBase``:所有插件的抽象基类,统一生命周期方法(``initialize`` /
  ``start`` / ``stop`` / ``health_check``)与状态机(pending -> initializing ->
  running -> stopped / error)。
- 各类型插件基类(``ConnectorPlugin`` 等):在 ``PluginBase`` 之上增加类型相关
  的抽象方法,具体实现由 ``plugins/builtin/`` 与 ``ai/rules/`` 提供。

设计原则:
- 元数据先行:注册阶段仅保留类与元数据,不实例化,便于按需懒加载与依赖排序。
- 生命周期显式:状态机字段由基类统一管理,子类只关心业务逻辑。
- 异步优先:所有 I/O 方法均为 ``async``,与上层 FastAPI / asyncio 事件循环一致。
"""

from __future__ import annotations

import enum
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    # 仅用于类型注解,避免运行期循环导入
    from ai.rules.base_strategy import StrategySignal


# ---------------- 枚举 ----------------


class PluginType(str, enum.Enum):
    """插件类型(12 类)。

    每个类型对应系统的一个可扩展维度,插件管理器按类型分组加载与查询。
    其中 theme / ui_component 为前端插件类型,后端仅在枚举中声明(便于统一
    注册表与市场浏览),不提供后端基类实现。
    """

    connector = "connector"  # 交易所连接器(封装下单 / 查询 / 持仓)
    strategy = "strategy"  # 交易策略(产出买卖信号)
    ai_engine = "ai_engine"  # AI 决策引擎(LLM / RL / 智能体编排)
    risk_rule = "risk_rule"  # 风控规则(下单前校验)
    data_source = "data_source"  # 数据源(行情 / 链上 / 链下)
    notifier = "notifier"  # 通知渠道(飞书 / 邮件 / Webhook)
    # ---- 新增 4 类后端插件 ----
    data_cleaner = "data_cleaner"  # 数据清洗器(K 线字段校验 / 异常剔除 / 填充)
    indicator = "indicator"  # 技术指标计算器(SMA / EMA / RSI / MACD ...)
    backtest_engine = "backtest_engine"  # 回测引擎(历史 K 线上跑策略)
    optimizer = "optimizer"  # 参数优化器(GA / 网格搜索 / 贝叶斯优化)
    # ---- 前端插件类型(后端无基类,仅占位以统一注册表) ----
    theme = "theme"  # 前端主题(明暗 / 品牌色)
    ui_component = "ui_component"  # 前端 UI 组件(自定义面板 / 图表卡片)


class PluginState(str, enum.Enum):
    r"""插件生命周期状态机。

    状态流转:
        pending -> initializing -> running -> stopped
                                  \-> error
        running -> stopped (正常停止)
        running -> error   (运行期异常)
        error   -> initializing (reload 后重新初始化)
    """

    pending = "pending"
    initializing = "initializing"
    running = "running"
    stopped = "stopped"
    error = "error"


# ---------------- 元数据 ----------------


@dataclass(frozen=True)
class PluginMetadata:
    """插件元数据(不可变,注册时确定)。

    Attributes:
        name: 插件唯一标识(全系统唯一,用于 ``get_plugin`` 查询,技术 id,如 ``grid_strategy``)。
        version: 语义化版本,用于热加载与兼容性校验。
        type: 插件类型,决定加载分组与接口契约。
        description: 人类可读描述(中文)。
        author: 作者 / 维护者。
        dependencies: 依赖的其他插件名列表(用于拓扑排序,先加载依赖)。
        config_schema: 配置项 JSON Schema,供管理界面渲染与运行期校验。
        display_name: 中文展示名(如"网格策略"),前端下拉优先显示此字段,空则回退到 name。
        display_name_en: 英文展示名(如"Grid"),供英文 locale 使用。
        category: 策略分类(如"趋势"/"网格"/"套利"/"AI"/"均值回归"/"动量"/"突破"/"海龟"/"定投"),
            前端下拉以 ``· {category}`` 后缀展示,空则回退到"通用"。
    """

    name: str
    version: str
    type: PluginType
    description: str = ""
    author: str = ""
    dependencies: list[str] = field(default_factory=list)
    config_schema: dict[str, Any] = field(default_factory=dict)
    # SD-4:前端 UI 扩展点插槽声明(可选)。
    # 声明该插件可挂载到哪些前端 PluginSlot(如 ["dashboard_widget", "settings_tab"]),
    # 供前端 plugin-registry 查询并渲染对应 UI 组件。仅 type=ui_component 的插件需要填写。
    ui_slots: list[str] = field(default_factory=list)
    # 前端展示用字段(2026-07-25 新增):name 是技术 id(如 grid_strategy),
    # display_name 是中文展示名(如"网格策略"),display_name_en 是英文展示名。
    # 三者均有默认空串,向后兼容老插件(未填则前端回退到 name)。
    display_name: str = ""
    display_name_en: str = ""
    category: str = ""
    # solo-017(2026-07-26):插件自定义 UI 视图声明(可选)。
    # 允许插件声明自己的"非配置表单"UI(如信号列表、统计图表、监控面板),
    # 前端 PluginUIRenderer 据此渲染对应视图,而非仅显示 config_schema 表单。
    #
    # 结构:list[dict],每项描述一个 UI 视图:
    #   {
    #     "name": "signals",           # 视图技术 id(唯一)
    #     "title": "信号列表",          # 展示标题
    #     "type": "table",              # 渲染类型:table / chart / metrics / markdown / iframe / custom
    #     "slot": "tab",                # 挂载位置:tab(详情 Tab)/ dashboard_widget / settings_tab / sidebar
    #     "data_endpoint": "/api/v1/plugins/{name}/signals",  # 拉取数据的 API 路径(可选)
    #     "refresh_sec": 10,            # 自动刷新间隔(可选,默认 0 不刷新)
    #     "columns": [...],             # type=table 时的列定义
    #     "chart_type": "line",         # type=chart 时的图表类型(line/bar/pie)
    #     "metrics": [...],             # type=metrics 时的指标定义
    #     "content": "..."              # type=markdown 时的静态内容
    #   }
    #
    # 安全说明:本字段仅声明 UI 元数据,不执行任何前端代码;前端用通用渲染器
    # (table/chart/metrics)按声明渲染,插件不直接提供 JS bundle,避免 XSS 风险。
    # type=custom/iframe 暂不支持(后续可加白名单机制)。
    ui_manifest: list[dict[str, Any]] = field(default_factory=list)
    # solo-017(2026-07-26):插件包元信息(可选,zip 上传时填)。
    # 当插件以 zip 压缩包形式上传时,记录包内结构信息供审计与展示:
    #   {
    #     "package_type": "zip",        # 包类型:py_single / zip_package
    #     "main_module": "my_plugin.py",# 入口模块(相对 zip 根)
    #     "files": ["my_plugin.py", "utils.py", "README.md"],  # 包内文件清单
    #     "extra_dirs": ["templates", "static"]  # 额外资源目录
    #   }
    package_info: dict[str, Any] = field(default_factory=dict)


# ---------------- 结果数据类 ----------------


@dataclass
class Decision:
    """AI 引擎产出的决策结果。

    由 ``AIEnginePlugin.make_decision`` 返回,字段对应 ``DecisionLog.decision_json``
    的结构,便于直接落库审计。
    """

    action: str  # buy / sell / hold / close
    symbol: str
    side: str  # long / short / none
    amount: float = 0.0
    price: float | None = None
    take_profit: float | None = None
    stop_loss: float | None = None
    confidence: float = 0.0  # [0, 1]
    reason: str = ""
    model: str = ""  # 实际使用的模型名(如 deepseek-v4-flash)
    latency_ms: int = 0
    token_usage: int = 0
    # 2026-07-28 v5: 补齐风控/杠杆/Agent消息字段,避免 _to_decision 转换时崩溃
    risk_approved: bool = True
    risk_note: str = ""
    leverage: int | None = None
    agent_messages: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class RiskCheckResult:
    """风控规则校验结果。

    ``passed=False`` 时 ``reason`` 必填,用于告警与审计。
    """

    passed: bool
    reason: str = ""
    rule_name: str = ""  # 命中的风控规则名
    severity: str = "info"  # info / warning / critical
    details: dict[str, Any] = field(default_factory=dict)


# ---- 新增:数据清洗 / 指标 / 回测 / 优化的结果数据类 ----


@dataclass
class CleanedData:
    """数据清洗结果。

    由 ``DataCleanerPlugin.clean`` 返回。``df`` 为清洗后的 DataFrame(或等价
    结构),``report`` 含清洗统计(剔除行数 / 填充列 / 异常标记等),``dropped``
    为被剔除的原始行(便于审计与回放)。

    Attributes:
        df: 清洗后的数据(pandas.DataFrame 或 list[dict])。
        report: 清洗报告(键值对统计)。
        dropped: 被剔除的异常行(可选,审计用)。
    """

    df: Any
    report: dict[str, Any] = field(default_factory=dict)
    dropped: list[Any] = field(default_factory=list)


@dataclass
class BacktestResult:
    """回测结果。

    由 ``BacktestEnginePlugin.run_backtest`` 返回,字段与
    ``ai.rl.gym_env.compute_performance_metrics`` 对齐,并扩展交易明细与净值曲线。

    Attributes:
        total_return: 总收益率(0.1 = 10%)。
        sharpe: 夏普比率(未年化,调用方按周期年化)。
        max_drawdown: 最大回撤(0.2 = 20%)。
        win_rate: 胜率(0~1)。
        trades: 交易明细列表(每条含 entry/exit/profit 等)。
        net_curve: 逐根 K 线的净值序列(初始为 1.0)。
        metrics: 扩展指标字典(供调用方追加自定义指标)。
    """

    total_return: float = 0.0
    sharpe: float = 0.0
    max_drawdown: float = 0.0
    win_rate: float = 0.0
    trades: list[dict[str, Any]] = field(default_factory=list)
    net_curve: list[float] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)


@dataclass
class OptResult:
    """参数优化结果。

    由 ``OptimizerPlugin.optimize`` 返回,封装最优参数与寻优轨迹。

    Attributes:
        best_params: 最优参数字典(参数名 -> 值)。
        best_score: 最优目标值(由 objective 定义,通常为夏普 - 回撤惩罚)。
        best_metrics: 最优参数下的回测指标字典。
        history: 各轮迭代的最优值轨迹(收敛曲线)。
        iterations: 实际迭代轮数。
        detail: 优化器私有扩展字段(如 GA 的种群规模 / 交叉概率)。
    """

    best_params: dict[str, Any] = field(default_factory=dict)
    best_score: float = 0.0
    best_metrics: dict[str, float] = field(default_factory=dict)
    history: list[float] = field(default_factory=list)
    iterations: int = 0
    detail: dict[str, Any] = field(default_factory=dict)


# ---------------- 插件基类 ----------------


class PluginBase(ABC):
    """所有插件的抽象基类。

    子类必须:
    1. 通过类属性 ``metadata`` 返回 ``PluginMetadata``;
    2. 实现生命周期方法 ``initialize`` / ``start`` / ``stop`` / ``health_check``。

    状态机由 ``_state`` 字段维护,基类提供 ``state`` 只读属性。子类不应直接
    修改 ``_state``,应通过基类提供的 ``_set_state``(受保护)在生命周期方法
    内部流转。
    """

    # 子类必须覆写为 ``PluginMetadata`` 实例
    metadata: PluginMetadata

    def __init__(self) -> None:
        self._state: PluginState = PluginState.pending
        # 运行期配置(initialize 时注入)
        self._config: dict[str, Any] = {}

    # ---- 状态 ----

    @property
    def state(self) -> PluginState:
        """当前生命周期状态。"""
        return self._state

    @property
    def name(self) -> str:
        """插件名(取自 metadata)。"""
        return self.metadata.name

    def _set_state(self, state: PluginState) -> None:
        """流转状态(供生命周期方法内部使用)。"""
        self._state = state

    # ---- 生命周期(子类实现) ----

    @abstractmethod
    async def initialize(self, config: dict[str, Any]) -> None:
        """初始化插件:注入配置、建立连接、加载资源。

        Args:
            config: 运行期配置(符合 ``metadata.config_schema``)。
        """

    @abstractmethod
    async def start(self) -> None:
        """启动插件:进入运行态,可被业务调用。"""

    @abstractmethod
    async def stop(self) -> None:
        """停止插件:释放资源,转为 stopped 态。"""

    @abstractmethod
    async def health_check(self) -> bool:
        """健康检查,返回插件是否可用。"""


# ---------------- 各类型插件基类 ----------------


class ConnectorPlugin(PluginBase):
    """交易所连接器插件。

    包装底层交易所适配器(如 CCXT),向上提供统一的下单 / 查询接口。
    一个 connector 插件可支持多交易所与多交易类型,具体能力由
    ``supported_exchanges`` / ``supported_trade_types`` 声明。
    """

    @abstractmethod
    async def get_adapter(
        self, tenant_id: Any, exchange: str, is_testnet: bool = False
    ) -> Any:
        """获取(或创建)指定租户 + 交易所的适配器实例。

        返回类型为 ``Any`` 以避免与 execution 层强耦合;实际为
        ``ExchangeConnection``(含 ``adapter`` 属性)。具体由内置
        ``CCXTConnectorPlugin`` 实现。
        """

    @abstractmethod
    def supported_exchanges(self) -> list[str]:
        """返回该连接器支持的交易所 id 列表。"""

    @abstractmethod
    def supported_trade_types(self) -> list[str]:
        """返回支持的交易类型(spot / futures / options)。"""


class StrategyPlugin(PluginBase):
    """交易策略插件。

    输入:行情快照(来自行情总线)+ 本地持仓;
    输出:``StrategySignal``(买卖 / 持有信号)。

    策略插件不直接下单,信号由上层 ``TraderEngine`` 决策循环消费,
    可叠加 AI 引擎 / 风控规则后再执行。这样策略可纯函数化、可回测。
    """

    @abstractmethod
    async def generate_signal(
        self,
        market_data: Any,
        positions: Any,
    ) -> StrategySignal:
        """根据行情与持仓生成交易信号。

        Args:
            market_data: 行情上下文(归一化行情 / K 线序列),由调用方组装。
            positions: 当前持仓列表(本地 ``Position`` 记录)。
        """

    @abstractmethod
    def get_config_schema(self) -> dict[str, Any]:
        """返回策略可调参数的 JSON Schema(覆盖 metadata.config_schema 中的策略参数)。"""


class AIEnginePlugin(PluginBase):
    """AI 决策引擎插件。

    接收策略信号 + 上下文(行情 / 持仓 / 账户),调用 LLM / RL / 智能体编排,
    产出最终 ``Decision``。不同实现可对接不同模型供应商(deepseek / openai /
    自托管)或不同范式(规则智能体 / 强化学习策略网络)。
    """

    @abstractmethod
    async def make_decision(self, context: Any) -> Decision:
        """基于上下文产出 AI 决策。

        Args:
            context: 决策上下文(策略信号 / 行情 / 持仓 / 账户余额 / 配置)。
        """

    @abstractmethod
    def get_supported_models(self) -> list[str]:
        """返回该引擎支持调用的模型列表(如 ``["deepseek-v4-flash", "deepseek-v4-pro"]``)。"""


class RiskRulePlugin(PluginBase):
    """风控规则插件。

    在订单提交前进行独立校验,多条规则可串联执行(任一失败即拦截)。
    典型规则:单笔金额上限、持仓敞口上限、最大回撤、熔断、黑名单交易对等。
    """

    @abstractmethod
    async def check(
        self,
        order_request: Any,
        positions: Any,
        config: dict[str, Any],
    ) -> RiskCheckResult:
        """对下单请求执行风控校验。

        Args:
            order_request: 待提交的 ``OrderRequest``。
            positions: 当前持仓列表。
            config: 规则运行期配置(阈值等)。
        """


class DataSourcePlugin(PluginBase):
    """数据源插件。

    对外提供 ``fetch_data(params) -> dict`` 通用拉取接口,适用于:
    - 行情订阅(MarketDataSourcePlugin 包装 MarketDataSubscriber);
    - 链上数据(地址监控 / Dune / Glassnode);
    - 链下数据(新闻 / 社媒情绪 / 宏观指标)。

    实时流式数据通过订阅行情总线消费,历史数据通过 ``fetch_data`` 拉取。
    """

    @abstractmethod
    async def fetch_data(self, params: dict[str, Any]) -> dict[str, Any]:
        """按参数拉取数据,返回归一化字典。

        具体字段由子插件约定(如 K 线序列 / 订单簿快照 / 新闻列表)。
        """


class NotifierPlugin(PluginBase):
    """通知渠道插件。

    实现 ``send(channel, message) -> bool`` 统一发送接口,覆盖飞书 / 邮件 /
    Webhook / SMS 等渠道。``channel`` 为渠道标识(如 ``"feishu"``, ``"email"``),
    由各 NotifierPlugin 自行解析。
    """

    @abstractmethod
    async def send(self, channel: str, message: str) -> bool:
        """向指定渠道发送消息,成功返回 True。"""


# ---- 新增:4 类后端插件基类 ----


class DataCleanerPlugin(PluginBase):
    """数据清洗器插件。

    对输入 DataFrame(或 K 线列表)做字段校验、异常剔除、缺失填充等清洗,
    返回 ``CleanedData``(清洗后数据 + 报告 + 被剔除行)。

    典型实现:
    - ``pandera`` 基于 schema 校验(K 线字段类型 + 范围);
    - ``pyod`` 基于异常检测(价格突刺 / 量为负)。
    """

    @abstractmethod
    async def clean(self, df: Any) -> CleanedData:
        """清洗输入数据,返回清洗结果。

        Args:
            df: 输入数据(pandas.DataFrame / list[dict] / list[Kline])。

        Returns:
            ``CleanedData`` 含清洗后数据、统计报告与被剔除行。
        """


class IndicatorPlugin(PluginBase):
    """技术指标计算器插件。

    输入 K 线序列 + 参数,输出指标字典(指标名 -> 数值或序列)。
    一个插件可计算一组相关指标(如 ``ta`` 库全量指标)。

    设计要点:
    - 纯计算,无 I/O(不访问行情总线 / DB),便于在回测 / 实盘复用;
    - 指标命名遵循 ``<lib>_<name>``(如 ``ta_rsi`` / ``ta_macd``),避免冲突;
    - 返回 dict 而非 DataFrame,调用方按需组装。
    """

    @abstractmethod
    async def calculate(self, df: Any, params: dict[str, Any]) -> dict[str, Any]:
        """计算技术指标。

        Args:
            df: K 线序列(pandas.DataFrame / list[dict] / list[Kline])。
            params: 指标参数(如 ``{"rsi_period": 14}``)。

        Returns:
            指标字典,键为指标名,值为数值或等长序列。
        """


class BacktestEnginePlugin(PluginBase):
    """回测引擎插件。

    在历史 K 线上运行策略,产出 ``BacktestResult``(收益 / 夏普 / 回撤 /
    交易明细 / 净值曲线)。不同实现可对接不同回测框架(自研 / backtrader /
    vectorbt)。

    策略对象 ``strategy`` 约定:
    - 实现 ``generate_signal(market_data, positions) -> StrategySignal``;
    - 或为可调用对象 ``strategy(klines, params) -> list[trade]``。
    具体由子插件约定,本基类不强约束。
    """

    @abstractmethod
    async def run_backtest(
        self,
        strategy: Any,
        data: Any,
        config: dict[str, Any],
    ) -> BacktestResult:
        """在历史数据上回测策略。

        Args:
            strategy: 策略对象(StrategyPlugin 实例或可调用对象)。
            data: 历史数据(K 线列表 / DataFrame)。
            config: 回测配置(初始资金 / 手续费 / 滑点等)。

        Returns:
            ``BacktestResult`` 含绩效指标与交易明细。
        """


class OptimizerPlugin(PluginBase):
    """参数优化器插件。

    在给定参数空间上搜索最优策略参数,目标函数 ``objective`` 由调用方提供
    (通常为回测后的夏普 - 回撤惩罚)。不同实现可对接不同优化框架
    (GA / 网格搜索 / 贝叶斯优化)。

    参数空间 ``param_space`` 约定为 ``list[dict]``,每项含 name / low / high /
    kind / choices(与 ``ai.evolution.ga_optimizer.ParamSpec`` 字段对齐)。
    """

    @abstractmethod
    async def optimize(
        self,
        strategy: Any,
        param_space: list[dict[str, Any]],
        objective: Any,
    ) -> OptResult:
        """在参数空间上搜索最优参数。

        Args:
            strategy: 策略对象(供 objective 回测用)。
            param_space: 参数空间(每项含 name / low / high / kind / choices)。
            objective: 目标函数 ``f(params) -> metrics_dict`` 或 ``f(params) -> float``。

        Returns:
            ``OptResult`` 含最优参数、最优值、寻优轨迹。
        """


__all__ = [
    "PluginType",
    "PluginState",
    "PluginMetadata",
    "PluginBase",
    "ConnectorPlugin",
    "StrategyPlugin",
    "AIEnginePlugin",
    "RiskRulePlugin",
    "DataSourcePlugin",
    "NotifierPlugin",
    # 新增 4 类后端插件基类
    "DataCleanerPlugin",
    "IndicatorPlugin",
    "BacktestEnginePlugin",
    "OptimizerPlugin",
    # 结果数据类
    "Decision",
    "RiskCheckResult",
    "CleanedData",
    "BacktestResult",
    "OptResult",
]
