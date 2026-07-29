"""Dump TraderCreate / TraderRead schema fields for API construction."""
from __future__ import annotations

import json

from saas.schemas import TraderCreate, TraderRead


def dump(model):
    print(f"=== {model.__name__} ===")
    for name, field in model.model_fields.items():
        ann = str(field.annotation)
        req = "required" if field.is_required() else f"default={field.default!r}"
        print(f"  {name}: {ann}  [{req}]")
    print()


dump(TraderCreate)
dump(TraderRead)

# enum values
from common.models import Exchange, TraderTradeType, TraderRiskLevel, TraderStatus
print("=== Exchange enum ===", [e.value for e in Exchange])
print("=== TraderTradeType ===", [e.value for e in TraderTradeType])
print("=== TraderRiskLevel ===", [e.value for e in TraderRiskLevel])
print("=== TraderStatus ===", [e.value for e in TraderStatus])
