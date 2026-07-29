"""RL 预置模型查找与元信息读取(SD-3)。

提供预置模型的发现、匹配与元信息读取能力,供:
- ``RLStrategyPlugin._load_model``:用户未提供自有模型时回退到匹配的预置模型;
- ``GET /api/v1/rl/preset-models``:列出全部可用预置模型供前端展示;
- ``train_preset.train_preset``:训练后写入此目录。

设计要点:
- 预置模型文件名约定:``{symbol_slug}_{timeframe}_ppo_v{N}.zip`` + 同名 ``.json``;
  symbol_slug = symbol 小写并将 ``/`` 替换为 ``_``(如 ``BTC/USDT`` → ``btc_usdt``)。
- 元信息 JSON 与 ``trainer.py`` 产出的格式兼容(``algorithm`` 字段),并扩展
  ``is_preset`` / ``symbol`` / ``timeframe`` / ``description`` 字段。
- 所有路径基于 ``settings.rl_preset_models_dir``,支持 ``.env`` 覆盖。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from common.config import settings

logger = logging.getLogger(__name__)

# 预置模型当前版本号(训练脚本据此命名 v1)
PRESET_VERSION: int = 1


def _preset_root() -> Path:
    """返回预置模型根目录绝对路径。

    ``settings.rl_preset_models_dir`` 为相对于 ``backend/`` 的路径,
    此处基于本文件位置(``backend/ai/rl/preset.py``)向上推导。
    """
    # 本文件:backend/ai/rl/preset.py → backend/ 为上三级
    backend_root = Path(__file__).resolve().parent.parent.parent
    return (backend_root / settings.rl_preset_models_dir).resolve()


def symbol_to_slug(symbol: str) -> str:
    """将交易对转为文件名安全的 slug:``BTC/USDT`` → ``btc_usdt``。"""
    return symbol.strip().lower().replace("/", "_").replace("-", "_")


def preset_model_filename(symbol: str, timeframe: str, version: int = PRESET_VERSION) -> str:
    """构造预置模型文件名(不含扩展名):``btc_usdt_1h_ppo_v1``。"""
    return f"{symbol_to_slug(symbol)}_{timeframe}_ppo_v{version}"


def get_preset_model_path(symbol: str, timeframe: str) -> Path | None:
    """查找匹配 symbol + timeframe 的预置模型 zip 路径;不存在返回 None。

    查找顺序:优先精确匹配 ``{slug}_{timeframe}_ppo_v{PRESET_VERSION}.zip``,
    回退到该 slug+timeframe 下任意版本号的最大版本。
    """
    root = _preset_root()
    if not root.exists():
        return None

    slug = symbol_to_slug(symbol)
    # 精确匹配当前版本
    exact = root / f"{preset_model_filename(symbol, timeframe)}.zip"
    if exact.exists():
        return exact

    # 回退:扫描该 symbol+timeframe 的所有版本,取最大
    prefix = f"{slug}_{timeframe}_ppo_v"
    candidates: list[tuple[int, Path]] = []
    for f in root.glob(f"{prefix}*.zip"):
        try:
            ver = int(f.stem[len(prefix):])
            candidates.append((ver, f))
        except ValueError:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def get_preset_meta_path(model_path: Path) -> Path:
    """返回模型同名元信息 JSON 路径(``xxx.zip`` → ``xxx.json``)。"""
    return model_path.with_suffix(".json")


def read_preset_meta(model_path: Path) -> dict[str, Any]:
    """读取预置模型元信息 JSON;文件缺失或解析失败返回空字典(降级安全)。"""
    meta_path = get_preset_meta_path(model_path)
    if not meta_path.exists():
        return {}
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - 元信息损坏不影响主流程
        logger.warning("[preset] 读取预置模型元信息失败 %s: %s", meta_path, exc)
        return {}


def list_preset_models() -> list[dict[str, Any]]:
    """列出全部可用预置模型(含元信息),供 API 端点消费。

    返回列表按 symbol 升序,每项含:
        - ``path``: zip 文件绝对路径
        - ``symbol`` / ``timeframe`` / ``algorithm`` / ``version``
        - ``is_preset``: 恒为 True
        - ``total_timesteps`` / ``train_metrics`` / ``created_at``(来自元信息)
        - ``description``: 人类可读说明
    """
    root = _preset_root()
    if not root.exists():
        return []

    results: list[dict[str, Any]] = []
    for zip_path in sorted(root.glob("*.zip")):
        meta = read_preset_meta(zip_path)
        # 从文件名反推 symbol/timeframe(兜底,元信息优先)
        name = zip_path.stem  # btc_usdt_1h_ppo_v1
        parts = name.rsplit("_ppo_v", 1)
        prefix = parts[0] if parts else name  # btc_usdt_1h
        # prefix = {slug}_{timeframe};slug 可能含 _ (如 btc_usdt),timeframe 不含 _
        # 从元信息取 symbol/timeframe 更可靠
        symbol = meta.get("symbol", "")
        timeframe = meta.get("timeframe", "")
        if not symbol or not timeframe:
            # 兜底:最后一个 _ 后为 timeframe
            idx = prefix.rfind("_")
            if idx > 0:
                timeframe = prefix[idx + 1:]
                slug = prefix[:idx]
                symbol = slug.replace("_", "/").upper() if not symbol else symbol

        results.append({
            "path": str(zip_path),
            "filename": zip_path.name,
            "symbol": symbol,
            "timeframe": timeframe,
            "algorithm": meta.get("algorithm", "ppo"),
            "version": meta.get("version", 1),
            "is_preset": True,
            "total_timesteps": meta.get("total_timesteps", 0),
            "train_metrics": meta.get("train_metrics", {}),
            "created_at": meta.get("created_at", 0),
            "description": meta.get(
                "description",
                f"预置通用 RL 模型({symbol} {timeframe}),基于历史数据训练,非特定币种优化",
            ),
        })

    results.sort(key=lambda x: x.get("symbol", ""))
    return results


__all__ = [
    "PRESET_VERSION",
    "symbol_to_slug",
    "preset_model_filename",
    "get_preset_model_path",
    "get_preset_meta_path",
    "read_preset_meta",
    "list_preset_models",
]
