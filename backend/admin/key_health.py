"""API Key 缺口检测与补齐提示。

基于 KeyStore 全量 Key 状态,按可配置的 ``_GAP_RULES`` 字典扫描缺口,
产出红 / 黄 / 绿三色健康度报告,并对红色缺口主动推送告警。

设计要点:
- **缺口规则可配置**:全部规则集中于 ``_GAP_RULES`` 字典,
  ``{(category, provider): {field: (missing_status, reason, suggestion)}}``,
  新增 / 删除规则无需改动检测逻辑。
- **零 mock**:直接读取 ``KeyStore.get_all_keys()`` 真实状态,
  字段缺失 / 禁用 / 空串均视为"缺失"。
- **告警不阻塞**:``scan_and_alert`` 内全部通知发送异常仅日志,
  不影响主流程;定时扫描循环异常自动恢复。
- **不修改 key_store.py**:仅调用 KeyStore 只读方法(get_all_keys / get_key)。

状态语义:
- ``RED``:必填缺失,影响核心功能(如飞书事件订阅 verification_token)。
- ``YELLOW``:可选缺失,影响完整鉴权(如百度千帆 secret_key / 各模型 default_model)。
- ``GREEN``:可选缺失但有 fallback,或字段已完整配置。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from admin.key_store import KeyCategory, KeyEntry, KeyStore

logger = logging.getLogger(__name__)


class KeyHealthStatus(str, Enum):
    """Key 健康度状态(红 / 黄 / 绿)。"""

    RED = "red"  # 必填缺失,影响核心功能
    YELLOW = "yellow"  # 可选缺失,影响完整鉴权
    GREEN = "green"  # 完整,或可选缺失但有 fallback


@dataclass
class KeyHealthReport:
    """单个 (category, provider, field) 的健康度报告条目。"""

    category: str
    provider: str
    field: str
    status: KeyHealthStatus
    reason: str
    suggestion: str

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict(status 转字符串)。"""
        d = asdict(self)
        d["status"] = self.status.value
        return d


# ---------------- 缺口规则(可配置) ----------------
# 规则键: (category_value, provider) -> {field_name: (missing_status, reason, suggestion)}
# - missing_status: 字段缺失时分配的状态(RED / YELLOW / GREEN)
# - reason: 缺失原因(展示给管理员)
# - suggestion: 补齐建议
# 字段在 KeyStore 中存在且 enabled=True 且 encrypted_value 非空时,报告状态为 GREEN。

_GAP_RULES: dict[tuple[str, str], dict[str, tuple[KeyHealthStatus, str, str]]] = {
    # ---------------- 红色(必填缺失,影响核心功能) ----------------
    # 飞书自建应用 verification_token / encrypt_key 已于 2026-07-23 补齐,
    # 此处保留规则:若后续被清空则再次标记为红色(影响事件订阅校验 + 双向 IM 控制)。
    # 注意:长连接模式(settings.feishu_longlink_enabled=True)下 verification_token 非必需,
    # 由 KeyHealthChecker._apply_overrides 运行时降级为 GREEN,不再上报红色告警。
    ("notifier", "feishu_app"): {
        "verification_token": (
            KeyHealthStatus.RED,
            "飞书自建应用 verification_token 未配置,事件订阅校验失败,双向 IM 控制不可用",
            "在飞书开发者后台「事件订阅」页获取 Verification Token,填入 KeyStore notifier/feishu_app/verification_token",
        ),
        "encrypt_key": (
            KeyHealthStatus.YELLOW,
            "飞书自建应用 encrypt_key 未配置,事件回调签名校验降级(可收消息但无法防篡改)",
            "在飞书开发者后台「事件订阅」页获取 Encrypt Key,填入 KeyStore notifier/feishu_app/encrypt_key",
        ),
    },
    # ---------------- 黄色(可选缺失,影响完整鉴权) ----------------
    ("cn_model", "baidu_qianfan"): {
        "secret_key": (
            KeyHealthStatus.YELLOW,
            "百度千帆 Secret Key 未配置,无法生成 access_token,调用鉴权不完整",
            "在百度智能云千帆控制台「应用详情」获取 Secret Key,与 api_key 配对填入",
        ),
        "base_url": (
            KeyHealthStatus.YELLOW,
            "百度千帆 base_url 未配置,默认走内置地址,可能与租户所在区域不匹配",
            "按租户区域填写百度千帆 RPC 端点 base_url(如 https://aip.baidubce.com/rpc/2.0/ai_custom/v1)",
        ),
        "default_model": (
            KeyHealthStatus.YELLOW,
            "百度千帆 default_model 未配置,调用方需显式传 model,易遗漏",
            "填写默认模型(如 ernie-4.0-8k-latest)",
        ),
    },
    ("cn_model", "kimi"): {
        "base_url": (
            KeyHealthStatus.YELLOW,
            "Kimi base_url 未配置,默认走内置地址,自定义代理 / 私有部署将失效",
            "填写 Kimi Moonshot OpenAI 兼容端点(如 https://api.moonshot.cn/v1)",
        ),
        "default_model": (
            KeyHealthStatus.YELLOW,
            "Kimi default_model 未配置,调用方需显式传 model,易遗漏",
            "填写默认模型(如 moonshot-v1-8k)",
        ),
    },
    ("cn_model", "minimax"): {
        "group_id": (
            KeyHealthStatus.YELLOW,
            "MiniMax group_id 未配置,部分接口(如 abab 系列鉴权)需要 group_id",
            "在 MiniMax 控制台「账户管理」获取 group_id 填入",
        ),
        "base_url": (
            KeyHealthStatus.YELLOW,
            "MiniMax base_url 未配置,默认走内置地址",
            "填写 MiniMax OpenAI 兼容端点(如 https://api.minimax.chat/v1)",
        ),
        "default_model": (
            KeyHealthStatus.YELLOW,
            "MiniMax default_model 未配置,调用方需显式传 model,易遗漏",
            "填写默认模型(如 abab6.5-chat)",
        ),
    },
    ("cn_model", "siliconflow"): {
        "default_model": (
            KeyHealthStatus.YELLOW,
            "SiliconFlow default_model 未配置,调用方需显式传 model,易遗漏",
            "填写默认对话模型(如 Qwen/Qwen2.5-7B-Instruct)",
        ),
        "embedding_model": (
            KeyHealthStatus.YELLOW,
            "SiliconFlow embedding_model 未配置,语义缓存 / 向量检索降级到默认",
            "填写默认嵌入模型(如 BAAI/bge-m3)",
        ),
        "rerank_model": (
            KeyHealthStatus.YELLOW,
            "SiliconFlow rerank_model 未配置,RAG 重排序阶段跳过",
            "填写默认重排序模型(如 BAAI/bge-reranker-v2-m3)",
        ),
    },
    ("cn_model", "agnes"): {
        "base_url": (
            KeyHealthStatus.YELLOW,
            "Agnes base_url 未配置,平台归属未确认,默认走内置地址可能失败",
            "确认 Agnes 平台归属后填入正确 base_url",
        ),
        "default_model": (
            KeyHealthStatus.YELLOW,
            "Agnes default_model 未配置,调用方需显式传 model,易遗漏",
            "填写默认模型(如 agnes-chat)",
        ),
    },
    ("global_model", "nvidia_nim"): {
        "default_model": (
            KeyHealthStatus.YELLOW,
            "NVIDIA NIM default_model 未配置(账户暂未充值,即使配置也需补 default_model)",
            "充值后填写默认模型(如 meta/llama-3.1-8b-instruct)",
        ),
    },
    ("global_model", "openai"): {
        "default_model": (
            KeyHealthStatus.YELLOW,
            "OpenAI default_model 未配置(账户暂未充值,即使配置也需补 default_model)",
            "充值后填写默认模型(如 gpt-4o-mini)",
        ),
    },
    ("global_model", "claude"): {
        "default_model": (
            KeyHealthStatus.YELLOW,
            "Claude default_model 未配置(账户暂未充值,即使配置也需补 default_model)",
            "充值后填写默认模型(如 claude-3-5-sonnet-latest)",
        ),
    },
    ("global_model", "gemini"): {
        "default_model": (
            KeyHealthStatus.YELLOW,
            "Gemini default_model 未配置(账户暂未充值,即使配置也需补 default_model)",
            "充值后填写默认模型(如 gemini-1.5-flash)",
        ),
    },
    ("global_model", "cohere"): {
        "default_model": (
            KeyHealthStatus.YELLOW,
            "Cohere default_model 未配置(账户暂未充值,即使配置也需补 default_model)",
            "充值后填写默认模型(如 command-r-plus)",
        ),
    },
    ("global_model", "together_ai"): {
        "default_model": (
            KeyHealthStatus.YELLOW,
            "Together AI default_model 未配置(账户暂未充值,即使配置也需补 default_model)",
            "充值后填写默认模型(如 meta-llama/Llama-3-8b-chat-hf)",
        ),
    },
    ("exchange", "binance_live"): {
        "api_key": (
            KeyHealthStatus.YELLOW,
            "Binance Live api_key 未配置,实盘下单不可用",
            "在 Binance 实盘账户 API 管理页创建 api_key 填入",
        ),
        "api_secret": (
            KeyHealthStatus.YELLOW,
            "Binance Live api_secret 未配置,实盘下单不可用",
            "在 Binance 实盘账户 API 管理页创建 api_secret 填入",
        ),
    },
    # ---------------- 绿色(可选,有 fallback) ----------------
    ("crypto_data", "bscscan"): {
        "api_key": (
            KeyHealthStatus.GREEN,
            "BscScan api_key 未配置,BSC 链上数据查询降级到免费速率(5 req/s)",
            "在 BscScan.io 申请 api_key 提升速率限制",
        ),
    },
    ("crypto_data", "arbiscan"): {
        "api_key": (
            KeyHealthStatus.GREEN,
            "Arbiscan api_key 未配置,Arbitrum 链上数据查询降级到免费速率",
            "在 Arbiscan.io 申请 api_key 提升速率限制",
        ),
    },
    ("crypto_data", "flipside"): {
        "api_key": (
            KeyHealthStatus.GREEN,
            "Flipside api_key 未配置,链上分析查询降级到公共速率",
            "在 Flipside Crypto 申请 api_key",
        ),
    },
    ("stock_data", "nasdaq_data_link"): {
        "api_key": (
            KeyHealthStatus.GREEN,
            "Nasdaq Data Link api_key 未配置,宏观数据查询降级到匿名速率",
            "在 Nasdaq Data Link 申请 api_key",
        ),
    },
    ("stock_data", "trading_economics"): {
        "api_key": (
            KeyHealthStatus.GREEN,
            "Trading Economics api_key 未配置,宏观经济指标查询不可用(fallback 到 FRED)",
            "在 Trading Economics 申请 api_key",
        ),
    },
    ("stock_data", "tushare"): {
        "api_key": (
            KeyHealthStatus.GREEN,
            "TuShare api_key 未配置,A 股 / 期货数据查询不可用(fallback 到 Alpha Vantage)",
            "在 TuShare 注册并申请 token",
        ),
    },
    ("notifier", "discord"): {
        "webhook_url": (
            KeyHealthStatus.GREEN,
            "Discord webhook_url 未配置,Discord 渠道降级跳过(有站内信 / 邮件 fallback)",
            "在 Discord 频道设置「整合 → Webhook」创建 webhook URL 填入",
        ),
    },
    ("notifier", "slack"): {
        "webhook_url": (
            KeyHealthStatus.GREEN,
            "Slack webhook_url 未配置,Slack 渠道降级跳过(有站内信 / 邮件 fallback)",
            "在 Slack App 设置「Incoming Webhooks」创建 webhook URL 填入",
        ),
    },
    ("notifier", "wechat_work"): {
        "webhook_url": (
            KeyHealthStatus.GREEN,
            "企业微信 webhook_url 未配置,企业微信渠道降级跳过(有站内信 / 邮件 fallback)",
            "在企业微信群机器人设置中创建 webhook URL 填入",
        ),
    },
    ("notifier", "smtp"): {
        "port": (
            KeyHealthStatus.GREEN,
            "SMTP port 未确认(默认 465 SSL / 587 STARTTLS,实测确认)",
            "实测 SMTP 登录后回填实际端口到 KeyStore",
        ),
        "use_tls": (
            KeyHealthStatus.GREEN,
            "SMTP use_tls 未配置(STARTTLS 开关,实测确认)",
            "实测 SMTP STARTTLS 握手后回填 use_tls=true/false",
        ),
        "use_ssl": (
            KeyHealthStatus.GREEN,
            "SMTP use_ssl 未配置(SSL 直连开关,实测确认)",
            "实测 SMTP SSL 直连后回填 use_ssl=true/false",
        ),
    },
}


class KeyHealthChecker:
    """Key 健康度检测器(单例)。

    - ``check_all()``:扫描全部缺口规则,返回 reports + summary + by_category。
    - ``check_key(category, provider, field)``:检测单个 (category, provider, field)。
    - ``get_gap_report(format)``:导出缺口报告(Markdown / JSON)。
    - ``scan_and_alert()``:扫描 + 红色缺口推送告警(不阻塞主流程)。
    """

    _instance: "KeyHealthChecker | None" = None

    def __new__(cls) -> "KeyHealthChecker":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False  # type: ignore[attr-defined]
        return cls._instance

    def __init__(self) -> None:
        if getattr(self, "_initialized", False):
            return
        self._initialized = True  # type: ignore[attr-defined]

    @classmethod
    def get_instance(cls) -> "KeyHealthChecker":
        """返回(惰性创建)全局单例。"""
        return cls()

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例(主要用于测试)。"""
        cls._instance = None

    # ---------------- 检测 ----------------

    def check_all(self) -> dict[str, Any]:
        """扫描全部缺口规则,返回 reports + summary + by_category。

        Returns:
            ``{reports: list[dict], summary: {red, yellow, green}, by_category: {cat: {red, yellow, green}}}``
        """
        store = KeyStore.get_instance()
        # 构建 (category_value, provider, field_name) -> KeyEntry 查找表
        key_map: dict[tuple[str, str, str], KeyEntry] = {}
        for cat, entries in store.get_all_keys().items():
            for entry in entries:
                key_map[(cat.value, entry.provider, entry.field_name)] = entry

        reports: list[dict[str, Any]] = []
        summary: dict[str, int] = {"red": 0, "yellow": 0, "green": 0}
        by_category: dict[str, dict[str, int]] = {}

        # 遍历缺口规则
        for (cat_val, provider), fields in _GAP_RULES.items():
            for field_name, (missing_status, reason, suggestion) in fields.items():
                # 运行时覆写(如长连接模式启用时 verification_token 非必需)
                missing_status, reason, suggestion = self._apply_overrides(
                    cat_val, provider, field_name,
                    missing_status, reason, suggestion,
                )
                report = self._build_report(
                    cat_val, provider, field_name,
                    key_map.get((cat_val, provider, field_name)),
                    missing_status, reason, suggestion,
                )
                reports.append(report.to_dict())
                # 汇总
                status_val = report.status.value
                summary[status_val] = summary.get(status_val, 0) + 1
                cat_bucket = by_category.setdefault(
                    cat_val, {"red": 0, "yellow": 0, "green": 0}
                )
                cat_bucket[status_val] = cat_bucket.get(status_val, 0) + 1

        # 排序:红色 > 黄色 > 绿色,再按 category / provider / field
        status_order = {"red": 0, "yellow": 1, "green": 2}
        reports.sort(
            key=lambda r: (
                status_order.get(r["status"], 99),
                r["category"],
                r["provider"],
                r["field"],
            )
        )
        return {
            "reports": reports,
            "summary": summary,
            "by_category": by_category,
        }

    def check_key(
        self, category: str, provider: str, field: str
    ) -> dict[str, Any]:
        """检测单个 (category, provider, field)。

        - 若该字段在缺口规则中:按规则评估。
        - 若不在规则中但存在于 KeyStore:存在 → GREEN,缺失 → GREEN(无规则视为非必需)。
        - 既不在规则也不在 KeyStore:返回 GREEN 状态(无需关注)。
        """
        store = KeyStore.get_instance()
        cat_enum: KeyCategory | None = None
        try:
            cat_enum = KeyCategory(category)
        except ValueError:
            return KeyHealthReport(
                category=category, provider=provider, field=field,
                status=KeyHealthStatus.GREEN,
                reason=f"非法分类: {category}",
                suggestion="",
            ).to_dict()

        entry = store.get_key(cat_enum, provider, field)
        rule = _GAP_RULES.get((category, provider), {}).get(field)
        if rule is None:
            # 无规则:存在 → GREEN,缺失 → GREEN(非必需)
            if entry is not None and entry.encrypted_value and entry.enabled:
                return KeyHealthReport(
                    category=category, provider=provider, field=field,
                    status=KeyHealthStatus.GREEN,
                    reason="已配置(无缺口规则,默认完整)",
                    suggestion="",
                ).to_dict()
            return KeyHealthReport(
                category=category, provider=provider, field=field,
                status=KeyHealthStatus.GREEN,
                reason="无缺口规则,默认完整(可选字段)",
                suggestion="",
            ).to_dict()

        missing_status, reason, suggestion = rule
        # 运行时覆写(如长连接模式启用时 verification_token 非必需)
        missing_status, reason, suggestion = self._apply_overrides(
            category, provider, field, missing_status, reason, suggestion
        )
        report = self._build_report(
            category, provider, field, entry, missing_status, reason, suggestion
        )
        return report.to_dict()

    @staticmethod
    def _apply_overrides(
        category: str,
        provider: str,
        field: str,
        missing_status: KeyHealthStatus,
        reason: str,
        suggestion: str,
    ) -> tuple[KeyHealthStatus, str, str]:
        """根据运行时配置覆写缺口规则的静态默认值。

        飞书长连接模式(``settings.feishu_longlink_enabled=True``)下,事件经长连接
        推送,无需 webhook ``verification_token`` 校验。此时若该字段缺失,降级为
        ``GREEN``(INFO 级,不进入红色告警推送),并改写 reason / suggestion,
        避免误报"双向 IM 控制不可用"。
        """
        if (
            category == "notifier"
            and provider == "feishu_app"
            and field == "verification_token"
        ):
            try:
                from common.config import settings

                longlink_on = bool(
                    getattr(settings, "feishu_longlink_enabled", False)
                )
            except Exception:  # noqa: BLE001 - 配置读取失败不阻塞检测
                longlink_on = False
            if longlink_on:
                return (
                    KeyHealthStatus.GREEN,
                    "长连接模式已启用,verification_token 非必需",
                    "如需切回 webhook 事件订阅模式,在 KeyStore "
                    "notifier/feishu_app/verification_token 补齐 Verification Token",
                )
        return missing_status, reason, suggestion

    @staticmethod
    def _build_report(
        category: str,
        provider: str,
        field: str,
        entry: KeyEntry | None,
        missing_status: KeyHealthStatus,
        reason: str,
        suggestion: str,
    ) -> KeyHealthReport:
        """根据 KeyEntry 状态与规则构建单条报告。

        字段缺失(KeyEntry 不存在 / encrypted_value 为空 / enabled=False)
        → 报告 status = missing_status(RED / YELLOW / GREEN)。
        字段完整 → 报告 status = GREEN(完整)。
        """
        if entry is None or not entry.encrypted_value or not entry.enabled:
            return KeyHealthReport(
                category=category, provider=provider, field=field,
                status=missing_status, reason=reason, suggestion=suggestion,
            )
        return KeyHealthReport(
            category=category, provider=provider, field=field,
            status=KeyHealthStatus.GREEN,
            reason=f"已配置(provider={provider},field={field})",
            suggestion="",
        )

    # ---------------- 导出 ----------------

    def get_gap_report(self, format: str = "markdown") -> str | dict[str, Any]:
        """导出缺口报告。

        Args:
            format: ``"markdown"`` 或 ``"json"``。

        Returns:
            markdown 格式返回 str;json 格式返回与 ``check_all()`` 相同的 dict。
        """
        result = self.check_all()
        if format == "json":
            return result
        if format == "markdown":
            return self._render_markdown(result)
        raise ValueError(f"不支持的导出格式: {format}(可选 markdown / json)")

    @staticmethod
    def _render_markdown(result: dict[str, Any]) -> str:
        """将 check_all() 结果渲染为 Markdown 文档。"""
        now = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        summary = result["summary"]
        reports = result["reports"]
        by_category = result["by_category"]

        red = summary.get("red", 0)
        yellow = summary.get("yellow", 0)
        green = summary.get("green", 0)

        lines: list[str] = []
        lines.append("# API Key 健康度报告")
        lines.append("")
        lines.append(f"**生成时间**:{now}")
        lines.append("")
        lines.append("## 汇总")
        lines.append("")
        lines.append(f"- 🔴 红色(必填缺失,影响核心功能):**{red}**")
        lines.append(f"- 🟡 黄色(可选缺失,影响完整鉴权):**{yellow}**")
        lines.append(f"- 🟢 绿色(完整 / 可选有 fallback):**{green}**")
        lines.append("")

        # 分类维度
        if by_category:
            lines.append("## 分类统计")
            lines.append("")
            lines.append("| 分类 | 红色 | 黄色 | 绿色 |")
            lines.append("|------|------|------|------|")
            for cat in sorted(by_category.keys()):
                bucket = by_category[cat]
                lines.append(
                    f"| {cat} | {bucket.get('red', 0)} | "
                    f"{bucket.get('yellow', 0)} | {bucket.get('green', 0)} |"
                )
            lines.append("")

        # 红色缺口
        red_reports = [r for r in reports if r["status"] == "red"]
        if red_reports:
            lines.append("## 🔴 红色缺口(影响核心功能,需立即补齐)")
            lines.append("")
            lines.append("| 分类 | Provider | 字段 | 原因 | 建议 |")
            lines.append("|------|----------|------|------|------|")
            for r in red_reports:
                lines.append(
                    f"| {r['category']} | {r['provider']} | `{r['field']}` | "
                    f"{r['reason']} | {r['suggestion']} |"
                )
            lines.append("")

        # 黄色缺口
        yellow_reports = [r for r in reports if r["status"] == "yellow"]
        if yellow_reports:
            lines.append("## 🟡 黄色缺口(影响完整鉴权,建议补齐)")
            lines.append("")
            lines.append("| 分类 | Provider | 字段 | 原因 | 建议 |")
            lines.append("|------|----------|------|------|------|")
            for r in yellow_reports:
                lines.append(
                    f"| {r['category']} | {r['provider']} | `{r['field']}` | "
                    f"{r['reason']} | {r['suggestion']} |"
                )
            lines.append("")

        # 绿色(可选缺失或完整)
        green_reports = [r for r in reports if r["status"] == "green"]
        if green_reports:
            lines.append("## 🟢 绿色(完整 / 可选有 fallback)")
            lines.append("")
            lines.append("| 分类 | Provider | 字段 | 原因 | 建议 |")
            lines.append("|------|----------|------|------|------|")
            for r in green_reports:
                lines.append(
                    f"| {r['category']} | {r['provider']} | `{r['field']}` | "
                    f"{r['reason']} | {r['suggestion']} |"
                )
            lines.append("")

        lines.append("---")
        lines.append("")
        lines.append(
            "> 报告由 KeyHealthChecker 自动生成。缺口规则维护于 "
            "`backend/admin/key_health.py` 的 `_GAP_RULES` 字典,新增 / 删除规则无需改动检测逻辑。"
        )
        return "\n".join(lines)

    # ---------------- 主动告警 ----------------

    async def scan_and_alert(self) -> dict[str, Any]:
        """扫描缺口 + 红色缺口推送告警(通知发送失败不阻塞)。

        Returns:
            扫描结果摘要 ``{red, yellow, green, alerted_admins}``。
        """
        try:
            result = self.check_all()
            red_reports = [
                r for r in result["reports"] if r["status"] == "red"
            ]
            summary = result["summary"]

            if not red_reports:
                logger.info(
                    "Key 健康度扫描完成:无红色缺口(summary=%s)", summary
                )
                return {**summary, "alerted_admins": 0}

            # 构造告警正文
            content_lines = [
                f"- {r['provider']}/{r['field']}({r['category']}):{r['reason']}"
                for r in red_reports
            ]
            content = "\n".join(content_lines)
            suggestion = "请尽快在后台管理 → 系统配置 → API Key 补齐缺失的必填字段"

            # 查询系统管理员用户(从 admin_emails 白名单解析)
            admins = await self._list_system_admins()
            if not admins:
                logger.warning(
                    "Key 缺口告警:未找到系统管理员用户(admin_emails 为空或无匹配),"
                    "红色缺口 %d 项仅记录日志", len(red_reports)
                )
                return {**summary, "alerted_admins": 0}

            # 每位管理员独立发送通知(其所属租户 + user_id 路由)
            from notifications import emit_event

            alerted = 0
            for admin in admins:
                payload = {
                    "tenant_id": str(admin["tenant_id"]),
                    "user_id": str(admin["id"]),
                    "title": "API Key 缺口告警",
                    "status": f"red={len(red_reports)}",
                    "detail": content,
                    "suggestion": suggestion,
                }
                try:
                    # 事件类型 system_alert(模板未命中时降级 SYSTEM_STATUS)
                    await emit_event("system_alert", payload)
                    alerted += 1
                except Exception as exc:  # noqa: BLE001 - 通知失败不阻塞
                    logger.warning(
                        "Key 缺口告警发送失败 admin=%s: %s",
                        admin.get("email", "?"), exc,
                    )

            logger.info(
                "Key 缺口告警已推送:红色 %d 项,通知管理员 %d / %d",
                len(red_reports), alerted, len(admins),
            )
            return {**summary, "alerted_admins": alerted}
        except Exception as exc:  # noqa: BLE001 - 扫描告警异常不影响主流程
            logger.exception("Key 健康度扫描告警异常: %s", exc)
            return {"red": 0, "yellow": 0, "green": 0, "alerted_admins": 0}

    @staticmethod
    async def _list_system_admins() -> list[dict[str, Any]]:
        """查询系统管理员用户列表(admin_emails 白名单匹配)。

        返回 [{id, tenant_id, email}],查询失败返回空列表(不抛异常)。
        """
        try:
            from common.config import settings
            from common.db import AsyncSessionLocal
            from common.models import User
            from common.rls import bypass_rls
            from sqlalchemy import select

            if not settings.admin_emails:
                return []

            async with AsyncSessionLocal() as session:
                await bypass_rls(session)
                rows = await session.execute(
                    select(User).where(User.email.in_(settings.admin_emails))
                )
                return [
                    {
                        "id": u.id,
                        "tenant_id": u.tenant_id,
                        "email": u.email,
                    }
                    for u in rows.scalars().all()
                ]
        except Exception as exc:  # noqa: BLE001 - DB 查询失败不阻塞告警
            logger.warning("查询系统管理员用户失败: %s", exc)
            return []


# ---------------- 定时扫描循环 ----------------


async def daily_scan_loop() -> None:
    """每日定时扫描 Key 缺口并告警(失败不退出,异常后 60s 继续)。

    由 ``backend/main.py`` lifespan startup 通过 ``asyncio.create_task`` 启动,
    在应用关闭时随事件循环取消。
    """
    # 启动后先等一个短延时(让 NotificationBus 等 worker 就绪)
    await asyncio.sleep(30)
    while True:
        try:
            await KeyHealthChecker.get_instance().scan_and_alert()
        except asyncio.CancelledError:
            logger.info("Key 健康度每日扫描任务已取消")
            raise
        except Exception as exc:  # noqa: BLE001 - 循环异常不退出
            logger.warning("Key 健康度每日扫描异常: %s", exc)
            await asyncio.sleep(60)
            continue
        # 24 小时后再扫一次
        await asyncio.sleep(86400)


__all__ = [
    "KeyHealthStatus",
    "KeyHealthReport",
    "KeyHealthChecker",
    "daily_scan_loop",
]
