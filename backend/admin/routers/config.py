"""模型 / 交易所 / 系统 / IM 配置 + 配置导入导出路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。

注意:``_default_models_config`` / ``_default_exchanges_config`` /
``_default_system_config`` / ``_default_risk_rules`` 默认值生成函数已上移至
``_shared.py``,因为 ``_ensure_configs_loaded``(共享层)需调用它们惰性初始化
全局状态。本模块仅保留 Telegram / 飞书 / IM 等 config 专用辅助函数。
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.errors import sanitize_error_detail
from common.models import AuditLog, User
from common.rls import bypass_rls

from ._shared import (
    ConfigDiffEntry,
    ConfigDiffResult,
    ConfigExportBundle,
    ConfigImportResult,
    ConfigResponse,
    ConfigUpdatePayload,
    _ensure_configs_loaded,
    _exchanges_config,
    _models_config,
    _risk_rules,
    _schedule_config_save,
    _system_config,
    _write_admin_audit,
)

logger = logging.getLogger(__name__)

router = APIRouter()


# ---------------- 模型 / 交易所 / 系统配置辅助 ----------------


def _sync_data_preparation_to_settings(config_patch: dict[str, Any]) -> None:
    """Solo-016 S-7:把 admin 提交的 data_preparation 配置热同步到 settings 对象。

    orchestrator / model_router 从 ``settings.data_preparation_*`` 读取配置,
    此函数在 admin PUT /models/config 时把变更同步过去,无需重启即可生效。
    """
    from common.config import settings

    dp = config_patch.get("data_preparation")
    if not isinstance(dp, dict):
        return
    if "enabled" in dp and isinstance(dp["enabled"], bool):
        settings.data_preparation_enabled = dp["enabled"]
    if "provider" in dp and isinstance(dp["provider"], str) and dp["provider"]:
        settings.data_preparation_provider = dp["provider"]
    if "model" in dp and isinstance(dp["model"], str) and dp["model"]:
        settings.data_preparation_model = dp["model"]


def _sync_captcha_to_settings(config_patch: dict[str, Any]) -> None:
    """QF-P2-5/P2-5b(solo-018):把 admin 提交的验证码配置热同步到 settings 对象。

    - captcha_enabled / captcha_type / captcha_length / captcha_ttl_sec:
      登录图形/算术验证码配置(供 captcha_service 使用)。
    - login_captcha_enabled: captcha_enabled 的 UI 别名(双向同步)。
    - register_email_verification_enabled:注册邮箱验证码开关。
    进程内立即生效;Redis 持久化保证跨重启保留(无需重启)。
    """
    from common.config import settings

    # 登录图形验证码(兼容 captcha_enabled / login_captcha_enabled 两种 key)
    captcha_on = None
    if "captcha_enabled" in config_patch and isinstance(config_patch["captcha_enabled"], bool):
        captcha_on = config_patch["captcha_enabled"]
    elif "login_captcha_enabled" in config_patch and isinstance(config_patch["login_captcha_enabled"], bool):
        captcha_on = config_patch["login_captcha_enabled"]
    if captcha_on is not None:
        settings.captcha_enabled = captcha_on
    if "captcha_type" in config_patch and isinstance(config_patch["captcha_type"], str):
        if config_patch["captcha_type"] in ("arithmetic", "image"):
            settings.captcha_type = config_patch["captcha_type"]
    if "captcha_length" in config_patch and isinstance(config_patch["captcha_length"], int):
        settings.captcha_length = max(3, min(8, config_patch["captcha_length"]))
    if "captcha_ttl_sec" in config_patch and isinstance(config_patch["captcha_ttl_sec"], int):
        settings.captcha_ttl_sec = max(60, min(3600, config_patch["captcha_ttl_sec"]))
    # 注册邮箱验证码开关
    if "register_email_verification_enabled" in config_patch and isinstance(
        config_patch["register_email_verification_enabled"], bool
    ):
        settings.register_email_verification_enabled = config_patch["register_email_verification_enabled"]


# ---------------- Telegram 配置辅助 ----------------


def _default_telegram_config() -> dict[str, Any]:
    """Telegram 机器人配置默认值(从 settings 派生,bot_token 脱敏)。

    bot_token 在响应中始终脱敏(仅显示末 4 位,前缀 ``***``),原始值不回传前端;
    PUT 时若提交 ``***xxxx`` 形态的脱敏值则保留原值不变(不覆盖)。
    """
    from common.config import settings

    token = settings.telegram_bot_token
    token_masked = f"***{token[-4:]}" if token and len(token) > 4 else ("***" if token else "")
    return {
        "enabled": settings.telegram_enabled,
        "bot_token_configured": bool(token),
        "bot_token_masked": token_masked,
        "chat_id": settings.telegram_chat_id,
        "group_id": settings.telegram_group_id,
        "webhook_url": settings.telegram_webhook_url,
        "secret_token_configured": bool(settings.telegram_secret_token),
        "poll_mode": settings.telegram_poll_mode,
    }


def _apply_telegram_config_update(payload: dict[str, Any]) -> dict[str, Any]:
    """将前端提交的 Telegram 配置覆盖到 settings(进程内生效,不持久化到 .env)。

    bot_token 处理:若值为脱敏形态(``***xxxx``)或空字符串,则保留原值不变;
    否则更新为新提交的值。secret_token 同理。
    """
    from common.config import settings

    if "enabled" in payload:
        settings.telegram_enabled = bool(payload["enabled"])
    if "chat_id" in payload:
        settings.telegram_chat_id = str(payload["chat_id"] or "")
    if "group_id" in payload:
        settings.telegram_group_id = str(payload["group_id"] or "")
    if "webhook_url" in payload:
        settings.telegram_webhook_url = str(payload["webhook_url"] or "")
    if "poll_mode" in payload:
        settings.telegram_poll_mode = bool(payload["poll_mode"])
    # bot_token:脱敏值(以 *** 开头)或空字符串不覆盖
    new_token = payload.get("bot_token")
    if new_token and not str(new_token).startswith("***"):
        settings.telegram_bot_token = str(new_token)
    # secret_token:同理
    new_secret = payload.get("secret_token")
    if new_secret and not str(new_secret).startswith("***"):
        settings.telegram_secret_token = str(new_secret)
    return _default_telegram_config()


# ---------------- IM 配置辅助(飞书 + Telegram 聚合) ----------------


def _default_feishu_config() -> dict[str, Any]:
    """飞书应用配置默认值(从 settings 派生,敏感字段脱敏)。

    app_secret / verification_token / encrypt_key 在响应中始终脱敏(仅显示末 4 位,
    前缀 ``***``);PUT 时若提交脱敏值则保留原值不变。
    """
    from common.config import settings

    def _mask(val: str) -> str:
        return f"***{val[-4:]}" if val and len(val) > 4 else ("***" if val else "")

    return {
        "app_id": settings.feishu_app_id,
        "app_secret_configured": bool(settings.feishu_app_secret),
        "app_secret_masked": _mask(settings.feishu_app_secret),
        "verification_token_configured": bool(settings.feishu_verification_token),
        "verification_token_masked": _mask(settings.feishu_verification_token),
        "encrypt_key_configured": bool(settings.feishu_encrypt_key),
        "encrypt_key_masked": _mask(settings.feishu_encrypt_key),
        "bot_webhook": settings.feishu_bot_webhook,
    }


def _default_im_config() -> dict[str, Any]:
    """IM 配置聚合(飞书应用 + Telegram 机器人),供 /config/im 端点返回。"""
    return {
        "feishu": _default_feishu_config(),
        "telegram": _default_telegram_config(),
    }


def _apply_im_config_update(payload: dict[str, Any]) -> dict[str, Any]:
    """应用 IM 配置更新(分别处理飞书与 Telegram 字段)。

    飞书字段直接覆盖到 settings(进程内生效);Telegram 委托
    ``_apply_telegram_config_update``。敏感字段(app_secret / verification_token /
    encrypt_key / bot_token)提交脱敏值(以 ``***`` 开头)或空串时不覆盖原值。
    """
    from common.config import settings

    feishu_payload = payload.get("feishu") or {}
    if isinstance(feishu_payload, dict):
        if "app_id" in feishu_payload:
            settings.feishu_app_id = str(feishu_payload.get("app_id") or "")
        # 敏感字段:脱敏值(以 *** 开头)或空串不覆盖
        new_secret = feishu_payload.get("app_secret")
        if new_secret and not str(new_secret).startswith("***"):
            settings.feishu_app_secret = str(new_secret)
        new_token = feishu_payload.get("verification_token")
        if new_token and not str(new_token).startswith("***"):
            settings.feishu_verification_token = str(new_token)
        new_encrypt = feishu_payload.get("encrypt_key")
        if new_encrypt and not str(new_encrypt).startswith("***"):
            settings.feishu_encrypt_key = str(new_encrypt)
        if "bot_webhook" in feishu_payload:
            settings.feishu_bot_webhook = str(feishu_payload.get("bot_webhook") or "")

    telegram_payload = payload.get("telegram") or {}
    if isinstance(telegram_payload, dict):
        _apply_telegram_config_update(telegram_payload)

    return _default_im_config()


# ---------------- 模型 / 交易所 / 系统配置端点 ----------------


@router.get("/models/config", response_model=ConfigResponse)
async def get_models_config(
    admin: User = Depends(require_admin),
) -> ConfigResponse:
    """模型配置管理(DeepSeek / 免费模型配置)。"""
    _ensure_configs_loaded()
    return ConfigResponse(config=_models_config)


@router.put("/models/config", response_model=ConfigResponse)
async def update_models_config(
    payload: ConfigUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> ConfigResponse:
    """编辑模型配置(整体覆盖内存配置)。"""
    _ensure_configs_loaded()
    before = dict(_models_config)  # Phase 4.5:变更前快照
    _models_config.update(payload.config)
    # Solo-016 S-7:数据整理模型配置热更新到 settings(无需重启)
    _sync_data_preparation_to_settings(payload.config)
    _schedule_config_save({"models"})
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="models_config.update",
        resource_type="models_config",
        resource_id=None,
        detail={"keys": list(payload.config.keys())},
        before=before,
        after=dict(_models_config),
        request=request,
    )
    await session.commit()
    return ConfigResponse(config=_models_config)


@router.get("/exchanges/config", response_model=ConfigResponse)
async def get_exchanges_config(
    admin: User = Depends(require_admin),
) -> ConfigResponse:
    """交易所配置。"""
    _ensure_configs_loaded()
    return ConfigResponse(config=_exchanges_config)


@router.put("/exchanges/config", response_model=ConfigResponse)
async def update_exchanges_config(
    payload: ConfigUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> ConfigResponse:
    """编辑交易所配置。"""
    _ensure_configs_loaded()
    before = dict(_exchanges_config)  # Phase 4.5:变更前快照
    _exchanges_config.update(payload.config)
    _schedule_config_save({"exchanges"})
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="exchanges_config.update",
        resource_type="exchanges_config",
        resource_id=None,
        detail={"keys": list(payload.config.keys())},
        before=before,
        after=dict(_exchanges_config),
        request=request,
    )
    await session.commit()
    return ConfigResponse(config=_exchanges_config)


@router.get("/system/config", response_model=ConfigResponse)
async def get_system_config(
    admin: User = Depends(require_admin),
) -> ConfigResponse:
    """系统配置。"""
    _ensure_configs_loaded()
    return ConfigResponse(config=_system_config)


@router.put("/system/config", response_model=ConfigResponse)
async def update_system_config(
    payload: ConfigUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> ConfigResponse:
    """编辑系统配置。"""
    _ensure_configs_loaded()
    before = dict(_system_config)  # Phase 4.5:变更前快照
    _system_config.update(payload.config)
    # 双向别名:如果提交了 login_captcha_enabled 也要同步 captcha_enabled,反之亦然
    if "login_captcha_enabled" in payload.config and isinstance(
        payload.config["login_captcha_enabled"], bool
    ):
        _system_config["captcha_enabled"] = payload.config["login_captcha_enabled"]
    if "captcha_enabled" in payload.config and isinstance(
        payload.config["captcha_enabled"], bool
    ):
        _system_config["login_captcha_enabled"] = payload.config["captcha_enabled"]
    # QF-P2-5/P2-5b(solo-018):验证码字段(登录/注册)热同步到 settings
    _sync_captcha_to_settings(payload.config)
    _schedule_config_save({"system"})
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="system_config.update",
        resource_type="system_config",
        resource_id=None,
        detail={"keys": list(payload.config.keys())},
        before=before,
        after=dict(_system_config),
        request=request,
    )
    await session.commit()
    return ConfigResponse(config=_system_config)


@router.get("/telegram/config", response_model=ConfigResponse)
async def get_telegram_config(
    admin: User = Depends(require_admin),
) -> ConfigResponse:
    """Telegram 机器人配置(bot_token 脱敏显示)。"""
    return ConfigResponse(config=_default_telegram_config())


@router.put("/telegram/config", response_model=ConfigResponse)
async def update_telegram_config(
    payload: ConfigUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> ConfigResponse:
    """编辑 Telegram 机器人配置(进程内生效,bot_token 脱敏值不覆盖)。

    bot_token 提交规则:
    - 提交脱敏值(``***xxxx``)或空字符串:保留原值不变;
    - 提交明文新值:更新 token。
    secret_token 同理。
    """
    new_config = _apply_telegram_config_update(payload.config)
    _schedule_config_save({"telegram"})
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="telegram_config.update",
        resource_type="telegram_config",
        resource_id=None,
        detail={"keys": list(payload.config.keys())},
        request=request,
    )
    await session.commit()
    return ConfigResponse(config=new_config)


# ---------------- IM 配置端点(飞书 + Telegram 聚合) ----------------


@router.get("/config/im", response_model=ConfigResponse)
async def get_im_config(
    admin: User = Depends(require_admin),
) -> ConfigResponse:
    """IM 配置(飞书应用 + Telegram 机器人,统一聚合,敏感字段脱敏)。"""
    return ConfigResponse(config=_default_im_config())


@router.put("/config/im", response_model=ConfigResponse)
async def update_im_config(
    payload: ConfigUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> ConfigResponse:
    """编辑 IM 配置(飞书 + Telegram,进程内生效,敏感字段脱敏值不覆盖)。

    payload.config 结构:{feishu: {...}, telegram: {...}};各敏感字段提交
    ``***xxxx`` 脱敏值或空串时保留原值不变。
    """
    new_config = _apply_im_config_update(payload.config)
    _schedule_config_save({"im", "telegram"})
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="im_config.update",
        resource_type="im_config",
        resource_id=None,
        detail={"keys": list(payload.config.keys())},
        request=request,
    )
    await session.commit()
    return ConfigResponse(config=new_config)


# ---------------- 配置导入导出(ASO-4.2) ----------------
# 提供全量配置快照导出(JSON 下载)+ 导入预览(Diff)+ 实际导入(应用变更)。
# 设计要点:
# - 敏感字段已由 _default_*_config() 与 KeyEntry.masked_value() 在导出时脱敏,
#   导出文件可安全跨环境迁移与版本备份;
# - 导入时若提交值为脱敏占位(``***``)、Fernet 密文(``gAAAAA`` 开头)或空串,
#   KeyStore.update_key() 自动跳过(保留目标环境原值),不会覆盖现有密钥;
# - 导入为危险操作,需 ``?confirm=true`` 二次确认;
# - 所有导入操作落库审计日志(action=admin.config.import)。


# 导出文件 schema 版本(后续兼容性升级用)
_CONFIG_EXPORT_SCHEMA_VERSION = "1.0"


def _collect_full_config() -> dict[str, Any]:
    """收集全量配置快照(用于导出 / Diff 比较)。

    敏感字段已由各 ``_default_*_config()`` 与 ``KeyEntry.masked_value()`` 脱敏,
    此处不重复处理。返回结构:
      {
        "models": {...}, "exchanges": {...}, "system": {...},
        "telegram": {...}, "im": {...}, "risk_rules": [...],
        "keys": { "<category>": { "<provider>": { "<field>": "<masked>" } } }
      }
    """
    from admin.key_store import KeyStore

    _ensure_configs_loaded()

    store = KeyStore.get_instance()
    all_keys = store.get_all_keys()

    # Key 序列化:按 category -> provider -> field -> masked_value
    keys_snapshot: dict[str, dict[str, dict[str, str]]] = {}
    for cat, entries in all_keys.items():
        cat_value = cat.value if hasattr(cat, "value") else str(cat)
        keys_snapshot[cat_value] = {}
        for e in entries:
            prov = keys_snapshot[cat_value].setdefault(e.provider, {})
            prov[e.field_name] = e.masked_value()

    return {
        "models": dict(_models_config),
        "exchanges": dict(_exchanges_config),
        "system": dict(_system_config),
        "telegram": _default_telegram_config(),
        "im": _default_im_config(),
        "risk_rules": list(_risk_rules),
        "keys": keys_snapshot,
    }


def _diff_value_at_path(
    before: Any,
    after: Any,
    path: str,
    section: str,
    changes: list[ConfigDiffEntry],
) -> None:
    """递归比较两个值,记录差异到 changes 列表。

    - dict:逐 key 比较,缺失 key 视为 added / removed;
    - list:按下标比较,长度不同时多出部分标为 added / removed;
    - 标量 / 类型不同:值不同标为 modified。
    """
    # 都是 dict:逐 key 比较
    if isinstance(before, dict) and isinstance(after, dict):
        all_keys = set(before.keys()) | set(after.keys())
        for k in sorted(all_keys):
            sub_path = f"{path}.{k}" if path else str(k)
            b = before.get(k)
            a = after.get(k)
            if k not in before:
                changes.append(
                    ConfigDiffEntry(
                        path=sub_path,
                        section=section,
                        field=str(k),
                        before=None,
                        after=a,
                        change_type="added",
                    )
                )
            elif k not in after:
                changes.append(
                    ConfigDiffEntry(
                        path=sub_path,
                        section=section,
                        field=str(k),
                        before=b,
                        after=None,
                        change_type="removed",
                    )
                )
            else:
                _diff_value_at_path(b, a, sub_path, section, changes)
        return
    # 都是 list:按下标比较
    if isinstance(before, list) and isinstance(after, list):
        max_len = max(len(before), len(after))
        for i in range(max_len):
            sub_path = f"{path}[{i}]"
            b = before[i] if i < len(before) else None
            a = after[i] if i < len(after) else None
            if i >= len(before):
                changes.append(
                    ConfigDiffEntry(
                        path=sub_path,
                        section=section,
                        field=f"[{i}]",
                        before=None,
                        after=a,
                        change_type="added",
                    )
                )
            elif i >= len(after):
                changes.append(
                    ConfigDiffEntry(
                        path=sub_path,
                        section=section,
                        field=f"[{i}]",
                        before=b,
                        after=None,
                        change_type="removed",
                    )
                )
            else:
                _diff_value_at_path(b, a, sub_path, section, changes)
        return
    # 标量 / 不同类型:值不同则 modified
    if before != after:
        changes.append(
            ConfigDiffEntry(
                path=path,
                section=section,
                field=path.rsplit(".", 1)[-1] if "." in path else path,
                before=before,
                after=after,
                change_type="modified",
            )
        )


def _count_unchanged(before: Any, after: Any) -> int:
    """递归统计两个值中相同的叶子节点数(用于 Diff 摘要)。"""
    if isinstance(before, dict) and isinstance(after, dict):
        count = 0
        for k in before:
            if k in after:
                count += _count_unchanged(before[k], after[k])
        return count
    if isinstance(before, list) and isinstance(after, list):
        count = 0
        for i in range(min(len(before), len(after))):
            count += _count_unchanged(before[i], after[i])
        return count
    return 1 if before == after else 0


def _diff_configs(
    before: dict[str, Any], after: dict[str, Any]
) -> ConfigDiffResult:
    """比较两个完整配置快照,返回 Diff 结果。"""
    changes: list[ConfigDiffEntry] = []
    for section in sorted(set(before.keys()) | set(after.keys())):
        b = before.get(section)
        a = after.get(section)
        if section not in before:
            _diff_value_at_path(None, a, section, section, changes)
        elif section not in after:
            _diff_value_at_path(b, None, section, section, changes)
        else:
            _diff_value_at_path(b, a, section, section, changes)

    added = sum(1 for c in changes if c.change_type == "added")
    removed = sum(1 for c in changes if c.change_type == "removed")
    modified = sum(1 for c in changes if c.change_type == "modified")
    unchanged = _count_unchanged(before, after)

    return ConfigDiffResult(
        added=added,
        removed=removed,
        modified=modified,
        unchanged=unchanged,
        changes=changes,
    )


def _apply_imported_config(
    imported: dict[str, Any],
) -> tuple[ConfigDiffResult, int]:
    """将导入的配置应用到内存与 KeyStore。

    - models / exchanges / system:用 update() 合并到内存 dict(整体覆盖语义);
    - telegram / im:复用 ``_apply_*_config_update()``,自动处理脱敏值(保留原值);
    - risk_rules:整体替换(列表);
    - keys:逐条调用 ``KeyStore.update_key()``,脱敏值(``***``)与密文
      (``gAAAAA`` 开头)自动跳过(由 KeyStore 内部判定)。

    Returns:
        (Diff 结果[应用前 vs 应用后], 跳过的脱敏字段数)
    """
    from admin.key_store import KeyCategory, KeyStore

    _ensure_configs_loaded()
    before = _collect_full_config()

    # 1. 内存配置 update(models / exchanges / system 整体合并)
    if isinstance(imported.get("models"), dict):
        _models_config.update(imported["models"])
    if isinstance(imported.get("exchanges"), dict):
        _exchanges_config.update(imported["exchanges"])
    if isinstance(imported.get("system"), dict):
        _system_config.update(imported["system"])

    # 2. risk_rules 整体替换
    if isinstance(imported.get("risk_rules"), list):
        _risk_rules.clear()
        _risk_rules.extend(imported["risk_rules"])

    # 3. telegram / im 配置应用(敏感字段脱敏值自动保留原值)
    if isinstance(imported.get("telegram"), dict):
        _apply_telegram_config_update(imported["telegram"])
    if isinstance(imported.get("im"), dict):
        _apply_im_config_update(imported["im"])

    # 4. keys:逐条 upsert(脱敏值会被 KeyStore.update_key 跳过)
    skipped_masked = 0
    keys_payload = imported.get("keys") or {}
    if isinstance(keys_payload, dict):
        store = KeyStore.get_instance()
        for cat_str, providers in keys_payload.items():
            if not isinstance(providers, dict):
                continue
            try:
                cat_enum = KeyCategory(cat_str)
            except ValueError:
                continue
            for prov, fields in providers.items():
                if not isinstance(fields, dict):
                    continue
                for field_name, value in fields.items():
                    if not isinstance(value, str):
                        continue
                    # 脱敏占位 / Fernet 密文 / 空串 → 视为未变更,跳过统计
                    if value == "***" or value.startswith("gAAAAA") or value == "":
                        skipped_masked += 1
                        continue
                    store.update_key(cat_enum, prov, field_name, value)

    # 5. 计算最终 Diff(应用后快照 vs 应用前)
    after = _collect_full_config()
    diff = _diff_configs(before, after)
    return diff, skipped_masked


@router.get("/config/export", response_model=ConfigExportBundle)
async def export_full_config(
    admin: User = Depends(require_admin),
) -> ConfigExportBundle:
    """导出全量配置(敏感字段脱敏,可安全下载与跨环境迁移)。

    返回 ``models / exchanges / system / telegram / im / risk_rules / keys`` 七大类
    的当前快照。所有敏感字段(api_key / secret / token / passphrase)已脱敏。
    导入时若提交脱敏值则保留目标环境原值不变。
    """
    return ConfigExportBundle(
        schema_version=_CONFIG_EXPORT_SCHEMA_VERSION,
        exported_at=datetime.now(timezone.utc).isoformat(),
        config=_collect_full_config(),
    )


def _parse_config_bundle(content: bytes) -> dict[str, Any]:
    """解析上传的配置 JSON 文件,兼容 {config: {...}} 与裸 {...} 两种形态。

    Raises:
        HTTPException(400):空文件 / 文件过大 / JSON 解析失败 / 格式不合法。
    """
    if not content:
        raise HTTPException(status_code=400, detail="空文件")
    # M12(2026-07-26):限制配置导入文件大小(5MB),防止超大 JSON 致 OOM。
    # 配置文件通常 <100KB,5MB 足够冗余;超过则拒绝。
    _MAX_CONFIG_IMPORT_SIZE = 5 * 1024 * 1024  # 5MB
    if len(content) > _MAX_CONFIG_IMPORT_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"配置文件过大({len(content)} bytes),上限 {_MAX_CONFIG_IMPORT_SIZE} bytes(5MB)",
        )
    try:
        bundle = json.loads(content)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400, detail=sanitize_error_detail(exc, context="admin.config_import")
        ) from exc

    if not isinstance(bundle, dict):
        raise HTTPException(status_code=400, detail="文件内容必须是 JSON 对象")

    # 兼容两种形态:{config: {...}} 或裸 {...}
    if "config" in bundle and isinstance(bundle["config"], dict):
        return bundle["config"]
    if any(k in bundle for k in ("models", "exchanges", "system", "keys")):
        return bundle
    raise HTTPException(
        status_code=400,
        detail="文件格式不合法:缺少 config 字段或任何已知配置段",
    )


@router.post("/config/import/preview", response_model=ConfigDiffResult)
async def preview_import_config(
    file: UploadFile = File(..., description="配置 JSON 文件"),
    admin: User = Depends(require_admin),
) -> ConfigDiffResult:
    """预览配置导入(仅 Diff,不落库)。

    接收导出的 JSON 文件,与当前配置比较返回 Diff 列表,
    不修改任何配置。供前端展示「将要变更的字段」。
    """
    content = await file.read()
    imported = _parse_config_bundle(content)
    _ensure_configs_loaded()
    before = _collect_full_config()
    return _diff_configs(before, imported)


@router.post("/config/import", response_model=ConfigImportResult)
async def import_full_config(
    request: Request,
    file: UploadFile = File(..., description="配置 JSON 文件"),
    confirm: bool = Query(
        False, description="二次确认(必须 true 才落库)"
    ),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> ConfigImportResult:
    """导入配置(应用变更到内存 + KeyStore + Redis 持久化)。

    流程:
    1. 解析 JSON 文件(兼容 ``{config: {...}}`` 与裸 ``{...}`` 两种形态);
    2. ``?confirm=true`` 二次确认校验;
    3. 应用到内存(``_models_config`` 等)与 KeyStore(``update_key``);
    4. 脱敏值(``***`` / ``gAAAAA`` 密文 / 空串)自动跳过,保留目标环境原值;
    5. 写入审计日志(action=admin.config.import);
    6. 返回 Diff 结果(应用前 vs 应用后)。

    安全说明:
    - 敏感字段提交脱敏值时不覆盖原值,可安全用于跨环境配置迁移;
    - 全程仅 admin 可访问,所有变更落审计日志。
    """
    if not confirm:
        raise HTTPException(
            status_code=400,
            detail="危险操作:导入配置需要 ?confirm=true 二次确认",
        )

    content = await file.read()
    imported = _parse_config_bundle(content)

    diff, skipped = _apply_imported_config(imported)
    # 持久化全部可能变更的 config 段(models/exchanges/system/risk_rules/telegram/im)
    _schedule_config_save()
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="config.import",
        resource_type="config_bundle",
        resource_id=None,
        detail={
            "added": diff.added,
            "removed": diff.removed,
            "modified": diff.modified,
            "skipped_masked": skipped,
            "filename": file.filename,
        },
        request=request,
    )
    await session.commit()

    logger.info(
        "配置导入完成: by=%s added=%d removed=%d modified=%d skipped=%d",
        admin.email,
        diff.added,
        diff.removed,
        diff.modified,
        skipped,
    )

    return ConfigImportResult(
        applied=True,
        diff=diff,
        skipped_masked=skipped,
        message=(
            f"导入完成:新增 {diff.added} / 删除 {diff.removed} / "
            f"修改 {diff.modified} / 跳过脱敏 {skipped}"
        ),
    )


# ---------------- 配置变更历史(ASO-4.5) ----------------


@router.get("/config/history")
async def list_config_audit_history(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    section: str | None = Query(
        None,
        description="按配置段筛选(models_config / exchanges_config / system_config / "
        "telegram_config / im_config / risk_rules / keys / 任意 *_update 后缀)",
    ),
    start: str | None = Query(None, description="起始时间 ISO8601"),
    end: str | None = Query(None, description="截止时间 ISO8601"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """配置变更历史查询(ASO-4.5)。

    返回所有 ``admin.*_config.update`` / ``admin.config.import`` / ``admin.risk_rule.*``
    / ``admin.key.*`` 等配置类写操作的审计日志,便于管理员回溯配置变更链路。

    每条记录的 ``detail`` 含:
    - ``before`` / ``after`` / ``summary``:变更前后快照与摘要(Phase 4.5);
    - ``trace_id``:请求链路 ID(ASO-4.5),可串联 X-Trace-ID 响应头与日志;
    - ``keys`` / ``reason`` 等额外字段(由各端点自行附加)。

    Args:
        section:按配置段筛选。常用值:
            - ``models_config`` / ``exchanges_config`` / ``system_config`` /
              ``telegram_config`` / ``im_config``:对应 *_update 动作;
            - ``risk_rules``:风控规则增删改;
            - ``keys``:API Key 写操作;
            - ``import``:配置导入操作。
            实际过滤为 ``action LIKE "%{section}%"``,故部分匹配亦可。
    """
    await bypass_rls(session)

    stmt = select(AuditLog).where(
        # 配置类动作前缀过滤(models_config.update / exchanges_config.update /
        # system_config.update / telegram_config.update / im_config.update /
        # config.import / risk_rule.* / key.*)
        or_(
            AuditLog.action.like("admin.%_config.update"),
            AuditLog.action == "admin.config.import",
            AuditLog.action.like("admin.risk_rule.%"),
            AuditLog.action.like("admin.key.%"),
            AuditLog.action.like("admin.notification_template.%"),
        )
    )
    if section:
        stmt = stmt.where(AuditLog.action.ilike(f"%{section}%"))
    if start:
        try:
            start_dt = datetime.fromisoformat(start)
            stmt = stmt.where(AuditLog.created_at >= start_dt)
        except ValueError:
            pass
    if end:
        try:
            end_dt = datetime.fromisoformat(end)
            stmt = stmt.where(AuditLog.created_at <= end_dt)
        except ValueError:
            pass

    stmt = stmt.order_by(AuditLog.created_at.desc())
    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.execute(
        stmt.offset((page - 1) * page_size).limit(page_size)
    )
    logs = rows.scalars().all()

    user_ids = {l.user_id for l in logs if l.user_id is not None}
    user_map: dict[uuid.UUID, str] = {}
    if user_ids:
        u_rows = await session.execute(select(User).where(User.id.in_(user_ids)))
        user_map = {u.id: u.email for u in u_rows.scalars().all()}

    items = [
        {
            "id": str(l.id),
            "action": l.action,
            "resource_type": l.resource_type,
            "resource_id": l.resource_id,
            "detail": l.detail or {},
            "user_email": user_map.get(l.user_id, "") if l.user_id else "",
            "ip": l.ip,
            "created_at": l.created_at.isoformat() if l.created_at else "",
        }
        for l in logs
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}
