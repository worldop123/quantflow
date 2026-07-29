"""波动率曲面构建与隐含波动率插值。

从真实期权链(各到期日 × 行权价的 call/put 市场价)计算隐含波动率矩阵,
形成"到期日 × 行权价 → IV"的二维曲面,并支持在任意 (strike, expiry) 处插值取 IV。

实现要点:
- ``fit_surface``:遍历期权链,用 :func:`options.pricing.implied_volatility` 从
  每个期权市场价反解 IV,组装成网格(以到期日 datetime + 行权价为坐标);
- ``get_iv``:双线性插值(在 (T, K) 空间,T 为年化到期时间)。曲面外外推取最近
  边界值,避免外推发散;
- 仅依赖标准库 + :mod:`options.pricing`,无外部数值库。

说明:此为"快照曲面",构建时锁定一组市场价;随时间推移 T 会缩短,需定期重建。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from options.pricing import implied_volatility

logger = logging.getLogger(__name__)

__all__ = ["VolatilitySurface", "SECONDS_PER_YEAR"]

# 一年的秒数(365 天),用于把到期时间换算为年化 T
SECONDS_PER_YEAR: float = 365.0 * 24.0 * 3600.0


class VolatilitySurface:
    """隐含波动率曲面(到期日 × 行权价 → IV)。

    Attributes:
        underlying: 标的(如 ``"BTC"``)。
        spot: 构建曲面时锁定的标的价格。
        risk_free_rate: 无风险利率(年化)。
        option_type: 用 call / put 构建曲面(默认 ``"call"``;实值深度过大时
            可用 put 互补,此处统一用 call)。
        expiries: 已排序的到期日列表(datetime,升序)。
        strikes: 已排序的行权价列表(升序)。
        iv_grid: ``{(expiry, strike): iv}`` 字典,缺失点不存。
    """

    def __init__(
        self,
        underlying: str,
        spot: float,
        risk_free_rate: float = 0.03,
        option_type: str = "call",
    ) -> None:
        self.underlying = underlying
        self.spot = float(spot)
        self.risk_free_rate = float(risk_free_rate)
        self.option_type = option_type
        self.expiries: list[datetime] = []
        self.strikes: list[float] = []
        # key: (expiry_dt, strike) -> iv;expiry_dt 为带时区 datetime
        self.iv_grid: dict[tuple[datetime, float], float] = {}
        # 构建时刻(用于 T 计算),固化以保持曲面自洽
        self._built_at: datetime = datetime.now(tz=timezone.utc)

    # ---- 构建 ----

    def fit_surface(self, option_chain: dict[str, Any]) -> int:
        """从期权链市场价计算 IV 矩阵。

        Args:
            option_chain: 由 :class:`options.connector.OptionsConnector.fetch_option_chain`
                返回的结构,形如::

                    {
                      "underlying": "BTC",
                      "spot": 65000.0,
                      "chain": {
                         "<expiry_iso>": [
                             {"symbol":..., "type":"call", "strike":60000.0,
                              "mid": 5300.0, "expiry": "<iso>"},
                             ...
                         ]
                      }
                    }

                每个期权条目需含 ``strike``、``type``、``mid``(或 ``mark``/``bid``/``ask``)、
                ``expiry``(ISO 字符串或 datetime)。

        Returns:
            成功拟合的 IV 点数(失败点被跳过并记录 warning)。
        """
        chain = option_chain.get("chain", {})
        # 优先用链中现价,其次用构造时传入的 spot
        spot = float(option_chain.get("spot") or self.spot)
        self.spot = spot
        self._built_at = datetime.now(tz=timezone.utc)
        self.iv_grid.clear()
        self.expiries = []
        self.strikes = []

        # 2026-07-26 CLEAN-14f:IV 求解失败采样统计。原 logger.debug 每条失败都
        # 打一条,刷屏且生产 APP_DEBUG=false 时全丢;改为计数 + 采样:首条 info
        # 留 sample,每 10 条 warning 汇总,结束时统一汇报。同时若 spot<=0 直接
        # 早退(由调用方 routes.py 返回明确 error,但此处再防御一次)。
        if spot <= 0:
            logger.warning(
                "波动率曲面构建跳过:spot=%s <= 0 underlying=%s(应由调用方拦截)",
                spot, self.underlying,
            )
            self.expiries = []
            self.strikes = []
            return 0

        strike_set: set[float] = set()
        expiry_set: set[datetime] = set()
        now = self._built_at
        fitted = 0
        iv_fail_count = 0
        iv_fail_sample: list[str] = []
        skip_expired = 0
        skip_type_mismatch = 0
        skip_no_price = 0

        for expiry_key, options in chain.items():
            for opt in options:
                try:
                    strike = float(opt["strike"])
                    otype = str(opt.get("type", "call")).lower()
                    price = _extract_price(opt)
                    expiry_dt = _parse_expiry(opt.get("expiry") or expiry_key)
                except (KeyError, ValueError, TypeError):
                    continue
                if price is None or price <= 0:
                    skip_no_price += 1
                    continue
                # 年化到期时间(相对构建时刻)
                t_years = (expiry_dt - now).total_seconds() / SECONDS_PER_YEAR
                if t_years <= 0:
                    # 已到期或到期日非法,跳过
                    skip_expired += 1
                    continue
                # 仅用与曲面 option_type 一致的腿构建(避免 call/put 混用造成套利违背)
                if otype and otype != self.option_type:
                    skip_type_mismatch += 1
                    continue
                try:
                    iv = implied_volatility(
                        price, spot, strike, t_years, self.risk_free_rate, self.option_type
                    )
                except ValueError as e:
                    iv_fail_count += 1
                    if len(iv_fail_sample) < 3:
                        iv_fail_sample.append(
                            f"K={strike} expiry={expiry_key} price={price} err={e}"
                        )
                    continue
                if not (0 < iv < 5.0):
                    iv_fail_count += 1
                    if len(iv_fail_sample) < 3:
                        iv_fail_sample.append(
                            f"K={strike} expiry={expiry_key} iv={iv} out_of_range"
                        )
                    continue
                self.iv_grid[(expiry_dt, strike)] = iv
                strike_set.add(strike)
                expiry_set.add(expiry_dt)
                fitted += 1

        self.expiries = sorted(expiry_set)
        self.strikes = sorted(strike_set)
        logger.info(
            "波动率曲面构建完成 underlying=%s spot=%s 点数=%d 到期日数=%d 行权价数=%d "
            "跳过(已到期=%d 类型不符=%d 无价格=%d IV 失败=%d)",
            self.underlying, spot, fitted, len(self.expiries), len(self.strikes),
            skip_expired, skip_type_mismatch, skip_no_price, iv_fail_count,
        )
        # IV 失败较多时 warning 提示(>10 或 >20% 总量)
        total_options = fitted + iv_fail_count + skip_expired + skip_type_mismatch + skip_no_price
        if iv_fail_count > 0 and (iv_fail_count > 10 or iv_fail_count * 5 > total_options):
            logger.warning(
                "IV 求解失败比例较高 underlying=%s 失败 %d/%d sample=%s",
                self.underlying, iv_fail_count, total_options, iv_fail_sample[:3],
            )
        return fitted

    # ---- 查询 ----

    def get_iv(self, strike: float, expiry: datetime) -> float | None:
        """在 (strike, expiry) 处插值取 IV。

        采用双线性插值(坐标:年化 T、行权价 K)。曲面外(超出已构建范围)
        取最近边界值(不外推,避免发散)。无任何数据时返回 ``None``。

        Args:
            strike: 行权价。
            expiry: 到期日(带时区 datetime;若 naive 视为 UTC)。

        Returns:
            隐含波动率;曲面为空或到期日已过返回 ``None``。
        """
        if not self.iv_grid:
            return None
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)

        now = self._built_at
        t_target = (expiry - now).total_seconds() / SECONDS_PER_YEAR
        if t_target <= 0:
            return None

        # 将到期日映射为年化 T 序列(与构建时一致,基于 _built_at)
        expiries_t = [
            (e - now).total_seconds() / SECONDS_PER_YEAR for e in self.expiries
        ]
        strikes = self.strikes

        # 行权价 / T 的区间定位
        k_lo, k_hi = _bracket(strikes, strike)
        t_lo, t_hi = _bracket(expiries_t, t_target)

        # 四个角点(缺失则用相邻可用点;若整个曲面在某维度只有 1 个点,退化为定值)
        def iv_at(t_idx: int, k_idx: int) -> float | None:
            exp_dt = self.expiries[t_idx]
            k = strikes[k_idx]
            return self.iv_grid.get((exp_dt, k))

        # 退化:单点曲面 / 边界外
        if t_lo == t_hi and k_lo == k_hi:
            return iv_at(t_lo, k_lo)

        # 在 K 维度插值(两行)
        def interp_k(t_idx: int) -> float | None:
            if k_lo == k_hi:
                return iv_at(t_idx, k_lo)
            iv_lo = iv_at(t_idx, k_lo)
            iv_hi = iv_at(t_idx, k_hi)
            if iv_lo is None or iv_hi is None:
                return iv_lo if iv_lo is not None else iv_hi
            w = (strike - strikes[k_lo]) / (strikes[k_hi] - strikes[k_lo])
            w = max(0.0, min(1.0, w))
            return iv_lo * (1.0 - w) + iv_hi * w

        if t_lo == t_hi:
            return interp_k(t_lo)

        v_lo = interp_k(t_lo)
        v_hi = interp_k(t_hi)
        if v_lo is None or v_hi is None:
            return v_lo if v_lo is not None else v_hi
        wt = (t_target - expiries_t[t_lo]) / (expiries_t[t_hi] - expiries_t[t_lo])
        wt = max(0.0, min(1.0, wt))
        return v_lo * (1.0 - wt) + v_hi * wt

    def to_dict(self) -> dict[str, Any]:
        """导出曲面为可序列化字典(供 API 返回 / 前端渲染)。"""
        matrix: dict[str, dict[str, float]] = {}
        for (exp_dt, strike), iv in self.iv_grid.items():
            key = exp_dt.isoformat()
            matrix.setdefault(key, {})[str(strike)] = round(iv, 6)
        return {
            "underlying": self.underlying,
            "spot": self.spot,
            "risk_free_rate": self.risk_free_rate,
            "option_type": self.option_type,
            "expiries": [e.isoformat() for e in self.expiries],
            "strikes": self.strikes,
            "iv_matrix": matrix,
            "built_at": self._built_at.isoformat(),
        }


# ---------------- 辅助函数 ----------------


def _extract_price(opt: dict[str, Any]) -> float | None:
    """从期权条目提取价格:优先中间价,其次 mark,再次 (bid+ask)/2,最后 bid/ask。"""
    mid = opt.get("mid")
    if mid is not None:
        try:
            return float(mid)
        except (TypeError, ValueError):
            pass
    mark = opt.get("mark")
    if mark is not None:
        try:
            return float(mark)
        except (TypeError, ValueError):
            pass
    bid = opt.get("bid")
    ask = opt.get("ask")
    if bid is not None and ask is not None:
        try:
            return (float(bid) + float(ask)) / 2.0
        except (TypeError, ValueError):
            pass
    if bid is not None:
        try:
            return float(bid)
        except (TypeError, ValueError):
            pass
    if ask is not None:
        try:
            return float(ask)
        except (TypeError, ValueError):
            pass
    return None


def _parse_expiry(value: Any) -> datetime:
    """解析到期日为带时区 datetime。支持 datetime / ISO 字符串 / 毫秒时间戳。"""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)):
        # 毫秒时间戳(ccxt 约定)
        dt = datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
    else:
        ts = str(value)
        # 兼容带 'Z' 的 ISO 串
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _bracket(sorted_vals: list[float], target: float) -> tuple[int, int]:
    """在升序列表中定位 target 的左右索引 [lo, hi]。

    - target ≤ 最小值 → (0, 0)(取边界)
    - target ≥ 最大值 → (n-1, n-1)(取边界)
    - 否则返回包围 target 的 (lo, hi),lo<hi。
    单元素列表返回 (0, 0)。
    """
    n = len(sorted_vals)
    if n == 0:
        return (0, 0)
    if n == 1:
        return (0, 0)
    if target <= sorted_vals[0]:
        return (0, 0)
    if target >= sorted_vals[-1]:
        return (n - 1, n - 1)
    # 二分查找包围区间
    lo, hi = 0, n - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if sorted_vals[mid] <= target:
            lo = mid
        else:
            hi = mid
    return (lo, hi)
