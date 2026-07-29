"""审计日志工具(Phase 4.5:操作审计增强)。

提供 before/after 快照与变更摘要的纯函数,供 ``admin/routes.py`` 的
``_write_admin_audit`` 与 ``plugins/upload.py`` 的插件生命周期端点复用,
统一审计 detail 结构,便于前端审计查看器渲染 diff。

设计要点:
- 仅做纯计算,不依赖 DB / ORM / FastAPI,避免循环导入;
- ``summarize_dict_changes`` 比较顶层 key(深度对比由前端查看器处理);
- ``build_audit_detail`` 向后兼容:未提供 before/after 时返回 extra(原 detail)。
"""

from __future__ import annotations

from typing import Any


def summarize_dict_changes(
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """对比两个 dict 的顶层 key,返回变更摘要列表。

    每项结构::

        {"key": <字段名>, "action": "added"|"removed"|"modified",
         "before": <旧值>, "after": <新值>}

    - ``added``:after 中存在但 before 中不存在;
    - ``removed``:before 中存在但 after 中不存在;
    - ``modified``:两者都存在但值不同(用 ``!=`` 比较,不深度递归)。

    Args:
        before: 变更前快照(可为 None,视为空 dict)。
        after: 变更后快照(可为 None,视为空 dict)。

    Returns:
        变更摘要列表(按 key 排序,无变更时为空列表)。
    """
    b = before or {}
    a = after or {}
    keys = set(b) | set(a)
    changes: list[dict[str, Any]] = []
    for k in sorted(keys):
        if k not in b:
            changes.append({"key": k, "action": "added", "before": None, "after": a[k]})
        elif k not in a:
            changes.append({"key": k, "action": "removed", "before": b[k], "after": None})
        elif b[k] != a[k]:
            changes.append({"key": k, "action": "modified", "before": b[k], "after": a[k]})
    return changes


def build_audit_detail(
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造审计 detail(before/after 快照 + 变更摘要 + 额外字段)。

    Phase 4.5 统一格式::

        {
            **extra,                      # 原 detail 字段(如 keys / reason)
            "before": <变更前快照>,        # 便于查看器渲染旧值
            "after":  <变更后快照>,         # 便于查看器渲染新值
            "summary": [<变更摘要列表>],    # 顶层 key 变更摘要
        }

    若 ``before`` 与 ``after`` 均为 None,则仅返回 ``extra``(向后兼容旧调用,
    旧调用只传 detail=extra)。

    Args:
        before: 变更前快照(整体覆盖式配置:变更前的完整 config dict)。
        after: 变更后快照(变更后的完整 config dict)。
        extra: 额外字段(如 ``{"keys": [...]}``、``{"reason": "..."}``)。

    Returns:
        审计 detail dict。
    """
    if before is None and after is None:
        return dict(extra or {})
    detail: dict[str, Any] = dict(extra or {})
    detail["before"] = before
    detail["after"] = after
    detail["summary"] = summarize_dict_changes(before, after)
    return detail


__all__ = ["summarize_dict_changes", "build_audit_detail"]
