"""数据质量子模块:K 线 schema 校验、异常检测、缺失插值、质量评分。

导出:
- ``DataCleaner``:K 线清洗器(pandera + PyOD + 插值 + 评分 + 门控);
- ``CleanedData``:清洗结果与质量元数据 dataclass;
- ``LOW_QUALITY_THRESHOLD``:低质量门控阈值(默认 80)。

降级:pandera / PyOD / pandas 任一未安装时,自动降级到纯 Python 实现。
"""

from __future__ import annotations

from data_quality.cleaner import (
    LOW_QUALITY_THRESHOLD,
    CleanedData,
    DataCleaner,
)

__all__ = [
    "DataCleaner",
    "CleanedData",
    "LOW_QUALITY_THRESHOLD",
]
