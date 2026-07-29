"""快速打印 Position 模型的所有列名。"""
from common.models import Position

cols = [(c.name, str(c.type)) for c in Position.__table__.columns]
for name, typ in cols:
    print(f"{name:<32} {typ}")
