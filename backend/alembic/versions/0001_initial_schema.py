"""initial schema baseline (QF-P4-1)

Revision ID: 0001
Revises:
Create Date: 2026-07-26

设计说明:
- 这是 Alembic 体系的初始基线迁移,标记 ``alembic_version = 0001``。
- **幂等是硬性要求**:现有数据库已被 ``backend/common/migrations.py`` 的
  ``ensure_schema()`` 用 ``Base.metadata.create_all`` + IF NOT EXISTS DDL 创建过
  全部表(users / tenants / traders / orders / positions / audit_logs /
  decision_logs / klines / plan_templates / external_market_snapshots /
  reconciliation_logs / ... 共 40+ 张表)。本迁移 upgrade 时再次调用
  ``Base.metadata.create_all(bind=op.get_bind())`` —— SQLAlchemy 内部对每张表
  先 ``SELECT ... FROM information_schema`` 探测,缺失才 CREATE,已存在跳过,
  完全幂等,不报错。
- **不手写 op.create_table** 的理由:40+ 张表 + 索引 + 外键 + 枚举类型手写
  极易漂移,且与 ORM 模型重复维护。直接复用 ORM 元数据(单一真相源)
  更稳健,且 ensure_schema 的 create_all 兜底已是同样行为,语义一致。
- **downgrade 不可逆**:基线迁移 downgrade 仅记录日志不 DROP 任何表
  (避免误操作删库)。需要回滚到 0001 之前的状态由人工 DBA 处理。
- 后续增量迁移(0002+)应针对**新增列 / 新增表 / 新增索引**写 op 调用,
  而非再跑 create_all。
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

from alembic import op

# 导入 ORM Base(metadata 包含全部表的 create_all 目标)
import sys
sys.path.insert(0, ".")  # 兜底:确保 common.* 可导入(容器内 /app 已在 path)
from common.models import Base  # noqa: E402

revision: str = "0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration.0001")


def upgrade() -> None:
    """幂等建全部 ORM 表(已存在的表跳过,不报错)。

    调用 ``Base.metadata.create_all(bind=op.get_bind())``:
    - SQLAlchemy 内部对每张表先 ``inspect`` 探测是否存在,缺失才 CREATE;
    - 已存在的表完全不触碰(不改列、不删表、不加索引);
    - 与 ``backend/common/migrations.py::ensure_schema`` 末尾的 create_all
      兜底行为一致,双重幂等保护。

    迁移完成后 alembic 在 ``alembic_version`` 表写入 revision='0001'。
    """
    bind = op.get_bind()
    created = Base.metadata.create_all(bind=bind, checkfirst=True)
    # create_all 返回 None(SQLAlchemy 1.4+),用 inspect 统计表数仅作日志
    try:
        from sqlalchemy import inspect

        inspector = inspect(bind)
        table_count = len(inspector.get_table_names())
        logger.info("0001 upgrade 完成:DB 当前共 %d 张表(checkfirst=True,幂等)", table_count)
    except Exception:  # noqa: BLE001 - 仅日志,不影响迁移
        logger.info("0001 upgrade 完成(Base.metadata.create_all 已执行)")


def downgrade() -> None:
    """基线不可逆:downgrade 仅记录日志,不 DROP 任何表。

    若需回滚到 alembic 未启用状态(删 alembic_version 表),由 DBA 手动:
        DROP TABLE IF EXISTS alembic_version;
    绝不在自动化迁移中 DROP 业务表,防止误删数据。
    """
    logger.warning("0001 downgrade 被调用,但基线迁移不可逆 —— 不 DROP 任何表(人工 DBA 处理)")
