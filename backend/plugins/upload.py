r"""插件上传与审核工作流(ASO-2.2)。

路由前缀 ``/api/v1/plugins``(由 ``main.py`` 在 ``plugins_router`` 之前挂载,
避免 ``/{name}`` 路径参数捕获 ``/upload`` 与 ``/submissions``):
- POST /upload                  上传插件包(.py 单文件或 .zip 压缩包,沙箱隔离 + AST 元数据提取)
- GET  /submissions             提交记录列表(分页 + status 筛选)
- GET  /submissions/{id}        详情(含 AST 提取的元数据)
- POST /submissions/{id}/review  进入审核态(status=reviewing)
- POST /submissions/{id}/approve 审核通过 → 复制到 PUBLISHED_DIR → hot_reload → status=published
- POST /submissions/{id}/reject  审核拒绝(附 reason)
- POST /submissions/{id}/revoke  撤回已发布(hot_unload + 文件删除)

设计要点:
- 安全隔离:上传文件先写入 ``REVIEW_DIR``(隔离,不进入 sys.path,
  不被 ``_DEFAULT_PLUGIN_DIRS`` 扫描),审核通过后才复制到 ``PUBLISHED_DIR``
  (= ``plugins/external``,与默认扫描目录一致)并通过 ``hot_reload`` 加载。
- AST 静态扫描:上传时解析 ``.py`` 文件提取 ``PluginMetadata`` 字面值
  (name/version/type/description/author/dependencies/config_schema/ui_slots/
  ui_manifest/...),不执行任何代码,供审核员预览与前端配置 UI 渲染。
- 状态机:pending → reviewing → approved → published → revoked
                    \-> rejected
- 版本管理:同一 (name, version) 唯一约束,防止重复发布。
- 鉴权(ASO-3.1):``require_admin_or_developer`` —— super_admin 或 developer 均可上传
  与查询提交记录;但 approve / reject / revoke 等审核流转仅 super_admin(写操作)
  走 ``require_admin``,developer 不能审自己的插件。

solo-017(2026-07-26):新增 .zip 压缩包支持(Phase 4 落地)。
- 上传 .zip:解压到 REVIEW_DIR/{sha_prefix}/,扫描所有 .py 找含 PluginMetadata 的主模块;
- 审核 approve:复制整个目录到 PUBLISHED_DIR/{name}_{version}_{sha}/,hot_reload_directory 加载;
- 支持 zip 内多 .py 互相 import(主模块 from utils import helper 也能工作)。
- 安全:zip slip 防护(禁止 .. 和绝对路径)+ 文件数限制 + 总解压大小限制。
"""

from __future__ import annotations

import ast
import hashlib
import io
import logging
import shutil
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin, require_admin_or_developer
from common.audit import build_audit_detail
from common.db import get_db
from common.errors import safe_http_detail
from common.models import AuditLog, PluginSubmission, PluginSubmissionStatus, Role, User
from plugins.base import PluginMetadata
from plugins.manager import PluginManager, get_plugin_manager

logger = logging.getLogger(__name__)

upload_router = APIRouter()


# ---------------- 路径常量(相对 CWD = backend/) ----------------

# 审核隔离目录:上传文件先写这里,不进入 sys.path,不被目录扫描器发现。
REVIEW_DIR = Path("plugins/uploads/review")
# 已发布目录:审核通过后复制到这里,与 _DEFAULT_PLUGIN_DIRS[1] = "plugins/external" 一致,
# 使得重启后插件可被目录扫描器重新发现(虽然 hot_reload 已显式加载)。
PUBLISHED_DIR = Path("plugins/external")

# 允许上传的扩展名(solo-017:新增 .zip 压缩包支持)
ALLOWED_EXTS: frozenset[str] = frozenset({".py", ".zip"})
MAX_UPLOAD_SIZE = 10 * 1024 * 1024  # 10MB,防止大文件耗尽磁盘(单文件或 zip 包)

# solo-017:zip 包解压安全限制
ZIP_MAX_FILES = 50  # zip 内最多文件数(防 zip bomb)
ZIP_MAX_TOTAL_SIZE = 50 * 1024 * 1024  # 解压后总大小上限 50MB
ZIP_FORBIDDEN_PATH_PATTERNS = ("..", "\\", "//")  # zip slip 防护(路径含这些片段则拒绝)


# ---------------- AST 静态扫描 ----------------


def _literal_or_attr(node: ast.AST) -> Any:
    """尝试解析字面量,失败则取属性名或变量名(不执行代码,安全)。

    用于解析 ``PluginMetadata(type=PluginType.strategy, ...)`` 中的
    ``PluginType.strategy`` —— ``ast.literal_eval`` 无法处理属性引用,
    故在此回退为属性名字符串(如 ``"strategy"``),与 ``PluginType`` 枚举值对齐。
    """
    try:
        return ast.literal_eval(node)
    except Exception:  # noqa: BLE001 - 非字面量降级取属性名
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Name):
            return node.id
        return None


def _extract_metadata_ast(source: str) -> dict[str, Any]:
    """AST 静态扫描提取 ``metadata = PluginMetadata(...)`` 字段(不执行代码)。

    遍历模块顶层 ``Assign`` 节点,查找 ``metadata = PluginMetadata(...)``
    形式的赋值,提取其关键字参数字面值。仅解析字面量(str/int/list/dict)
    与枚举属性引用(如 ``PluginType.strategy``),不执行任何代码,安全隔离。

    Args:
        source: 插件 .py 文件源码字符串。

    Returns:
        含以下键的字典(缺失字段为空默认值,不抛异常):
        - name / version / type / description / author / display_name /
          display_name_en / category  (str)
        - dependencies / ui_slots  (list[str])
        - config_schema  (dict)
    """
    empty: dict[str, Any] = {
        "name": "",
        "version": "",
        "type": "",
        "description": "",
        "author": "",
        "display_name": "",
        "display_name_en": "",
        "category": "",
        "dependencies": [],
        "ui_slots": [],
        "config_schema": {},
        "ui_manifest": [],  # solo-017:插件自定义 UI 视图声明
        "package_info": {},  # solo-017:zip 包元信息(运行时填,AST 提取留空)
    }
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        logger.warning("AST 解析失败(语法错误): %s", exc)
        return {**empty, "description": f"[AST 解析失败: {exc}]"}

    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        # targets 中找名为 metadata 的目标
        is_metadata_target = any(
            isinstance(t, ast.Name) and t.id == "metadata" for t in node.targets
        )
        if not is_metadata_target:
            continue
        if not isinstance(node.value, ast.Call):
            continue
        call = node.value
        # func 可能是 Name(PluginMetadata(...))或 Attribute(SomeMod.PluginMetadata(...))
        func_name = ""
        if isinstance(call.func, ast.Name):
            func_name = call.func.id
        elif isinstance(call.func, ast.Attribute):
            func_name = call.func.attr
        if func_name != "PluginMetadata":
            continue
        # 提取关键字参数
        result = dict(empty)
        for kw in call.keywords:
            if kw.arg is None:
                continue  # **kwargs 展开,跳过
            val = _literal_or_attr(kw.value)
            if val is None:
                continue
            result[kw.arg] = val
        return result
    return empty


# ---------------- zip 包解压与扫描(solo-017) ----------------


def _validate_zip_paths(filenames: list[str]) -> None:
    """校验 zip 内文件路径安全性,防止 zip slip 攻击。

    拒绝以下危险路径:
    - 绝对路径(以 / 开头,Windows 下以 C:\\ 等开头)
    - 包含 ``..`` 的相对路径(可逃逸目标目录)
    - 包含反斜杠的路径(跨平台兼容性 + 防 Windows 路径绕过)

    Raises:
        ValueError: 任一路径非法时抛出,含具体路径名。
    """
    for fname in filenames:
        if not fname:
            continue
        # 绝对路径检测(Unix / Windows)
        if fname.startswith("/") or (len(fname) >= 2 and fname[1] == ":"):
            raise ValueError(f"zip 内含绝对路径(禁止): {fname}")
        for pat in ZIP_FORBIDDEN_PATH_PATTERNS:
            if pat in fname:
                raise ValueError(f"zip 内含危险路径片段 '{pat}'(禁止): {fname}")


def _extract_zip_metadata(
    zip_content: bytes,
) -> tuple[dict[str, Any], str, str, list[str]]:
    """从 zip 字节流提取插件元数据 + 主模块源码 + 文件清单。

    流程:
    1. 用 ``zipfile.ZipFile`` 内存读取 zip;
    2. 校验路径安全性(zip slip 防护)+ 文件数限制;
    3. 遍历所有 ``.py`` 文件,AST 扫描提取 ``PluginMetadata``;
    4. 取首个有有效 ``name`` + ``version`` 的模块作为主模块;
    5. 在主模块的 metadata 上附加 ``package_info``(zip 包结构信息)。

    Args:
        zip_content: zip 文件原始字节流。

    Returns:
        Tuple ``(metadata, main_source, main_filename, all_files)``:
        - ``metadata``: 含 PluginMetadata 字段 + ``package_info`` 的字典;
        - ``main_source``: 主模块源码(供 H13 安全扫描用);
        - ``main_filename``: 主模块在 zip 内的相对路径;
        - ``all_files``: zip 内全部文件清单。

    Raises:
        ValueError: zip 格式错误 / 路径非法 / 文件超限 / 无有效 metadata。
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_content))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"不是有效的 zip 文件: {exc}") from exc

    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        filenames = [i.filename for i in infos]
        # 1. 安全检查
        _validate_zip_paths(filenames)
        if len(filenames) > ZIP_MAX_FILES:
            raise ValueError(
                f"zip 内文件数超限({len(filenames)} > {ZIP_MAX_FILES}),防止 zip bomb"
            )
        # 2. 总解压大小检查
        total_uncompressed = sum(i.file_size for i in infos)
        if total_uncompressed > ZIP_MAX_TOTAL_SIZE:
            raise ValueError(
                f"zip 解压后总大小超限({total_uncompressed} > {ZIP_MAX_TOTAL_SIZE} bytes)"
            )

        # 3. 扫描所有 .py 文件,找含 PluginMetadata 的主模块
        py_files = sorted([f for f in filenames if f.endswith(".py")])
        if not py_files:
            raise ValueError("zip 内未找到任何 .py 文件")
        main_metadata: dict[str, Any] | None = None
        main_source = ""
        main_filename = ""
        other_metadatas: list[tuple[str, dict[str, Any]]] = []
        for fname in py_files:
            try:
                raw = zf.read(fname)
                source = raw.decode("utf-8", errors="replace")
            except Exception as exc:  # noqa: BLE001
                logger.debug("zip 内 %s 读取失败(跳过): %s", fname, exc)
                continue
            meta = _extract_metadata_ast(source)
            if not meta["name"] or not meta["version"]:
                continue  # 无有效 metadata,跳过
            if main_metadata is None:
                main_metadata = meta
                main_source = source
                main_filename = fname
            else:
                other_metadatas.append((fname, meta))

        if main_metadata is None:
            raise ValueError(
                "zip 内未找到包含有效 metadata = PluginMetadata(name=..., version=...) 的 .py 文件"
            )
        if other_metadatas:
            logger.warning(
                "zip 内发现多个 PluginMetadata,以 %s 为主模块,其余忽略: %s",
                main_filename,
                [f for f, _ in other_metadatas],
            )

        # 4. 附加 package_info
        main_metadata["package_info"] = {
            "package_type": "zip",
            "main_module": main_filename,
            "files": filenames,
            "extra_py_modules": [f for f, _ in other_metadatas],
        }
        return main_metadata, main_source, main_filename, filenames


# ---------------- Pydantic 响应模型 ----------------


class PluginSubmissionRead(BaseModel):
    """插件提交记录视图。"""

    id: str
    name: str
    version: str
    type: str
    description: str = ""
    author_display: str = ""
    dependencies: list[str] = Field(default_factory=list)
    config_schema: dict[str, Any] = Field(default_factory=dict)
    # solo-017:插件自定义 UI 视图声明(供前端 PluginUIRenderer 渲染)
    ui_manifest: list[dict[str, Any]] = Field(default_factory=list)
    # solo-017:zip 包元信息(package_type/main_module/files)
    package_info: dict[str, Any] = Field(default_factory=dict)
    author_email: str = ""
    file_sha256: str
    size_bytes: int = 0
    mime_type: str = ""
    notes: str = ""
    reviewer_notes: str = ""
    status: str
    submitted_at: str
    reviewed_at: str | None = None
    reviewer_id: str | None = None
    published_plugin_name: str | None = None
    reject_reason: str = ""
    dependency_check: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "依赖检查结果(Phase 4.3,读取时实时计算,不持久化):"
            "缺失依赖 / 自依赖 / 循环依赖 / 已注册依赖版本。"
        ),
    )

    @classmethod
    def from_orm_row(
        cls,
        row: PluginSubmission,
        *,
        dependency_check: dict[str, Any] | None = None,
    ) -> "PluginSubmissionRead":
        """从 ORM 行构造响应(UTC ISO 格式时间)。

        Args:
            row: 提交记录 ORM 行。
            dependency_check: 可选依赖检查结果(读取端点实时计算后注入)。
                不传则为空字典(列表/详情端点会注入实际值)。
        """
        return cls(
            id=str(row.id),
            name=row.name,
            version=row.version,
            type=row.type,
            description=row.description,
            author_display=row.author_display,
            dependencies=list(row.dependencies or []),
            config_schema=dict(row.config_schema or {}),
            ui_manifest=list(getattr(row, "ui_manifest", None) or []),
            package_info=dict(getattr(row, "package_info", None) or {}),
            author_email=row.author_email,
            file_sha256=row.file_sha256,
            size_bytes=row.size_bytes,
            mime_type=row.mime_type,
            notes=row.notes,
            reviewer_notes=row.reviewer_notes,
            status=row.status,
            submitted_at=row.submitted_at.isoformat() if row.submitted_at else "",
            reviewed_at=row.reviewed_at.isoformat() if row.reviewed_at else None,
            reviewer_id=str(row.reviewer_id) if row.reviewer_id else None,
            published_plugin_name=row.published_plugin_name,
            reject_reason=row.reject_reason,
            dependency_check=dependency_check or {},
        )


class PluginSubmissionListResponse(BaseModel):
    """提交记录列表(分页)。"""

    items: list[PluginSubmissionRead]
    total: int
    page: int
    page_size: int


class PluginUploadResponse(BaseModel):
    """上传结果。"""

    submission_id: str
    name: str
    version: str
    type: str
    status: str
    file_sha256: str
    size_bytes: int
    dependency_check: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "依赖检查结果(Phase 4.3):缺失依赖 / 自依赖 / 循环依赖 / "
            "已注册依赖版本。仅作预警,不阻断上传。"
        ),
    )


class PluginSubmissionActionResponse(BaseModel):
    """审核操作结果。"""

    submission_id: str
    status: str
    published_plugin_name: str | None = None
    message: str = ""


class RejectPayload(BaseModel):
    """拒绝请求体。"""

    reason: str = Field(min_length=1, description="拒绝原因")
    reviewer_notes: str = ""


# ---------------- 工具函数 ----------------


def _ensure_dirs() -> None:
    """启动时确保 REVIEW_DIR 与 PUBLISHED_DIR 存在。"""
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    PUBLISHED_DIR.mkdir(parents=True, exist_ok=True)


def _hash_file_content(content: bytes) -> str:
    """计算文件内容 SHA256(用于去重与完整性校验)。"""
    return hashlib.sha256(content).hexdigest()


def _published_filename(name: str, version: str, sha_prefix: str) -> str:
    """生成已发布文件名:{name}_{version}_{sha前8位}.py,避免冲突。

    solo-017:仅用于 .py 单文件上传;.zip 上传改用 ``_published_dirname`` 生成目录名。
    """
    safe_name = name.replace("/", "_").replace(" ", "_")
    return f"{safe_name}_{version}_{sha_prefix}.py"


def _published_dirname(name: str, version: str, sha_prefix: str) -> str:
    """solo-017:生成已发布目录名(zip 包解压目录):{name}_{version}_{sha前8位}/。"""
    safe_name = name.replace("/", "_").replace(" ", "_")
    return f"{safe_name}_{version}_{sha_prefix}"


def _build_review_path(filename: str, sha_prefix: str) -> Path:
    """生成 REVIEW_DIR 下的存储路径(避免与同名上传冲突)。

    solo-017:对 .py 单文件返回 ``{stem}_{sha}.py``;对 .zip 包返回
    ``{stem}_{sha}.zip``(zip 文件本身)+ 同名目录(解压内容)。
    """
    suffix = Path(filename).suffix.lower()  # .py / .zip
    stem = Path(filename).stem
    return REVIEW_DIR / f"{stem}_{sha_prefix}{suffix}"


def _build_review_dir(sha_prefix: str) -> Path:
    """solo-017:zip 上传的解压目录路径 REVIEW_DIR/{stem}_{sha}/。"""
    return REVIEW_DIR / f"zip_{sha_prefix}"


def _save_zip_to_review(
    zip_content: bytes,
    zip_filename: str,
    sha_prefix: str,
) -> tuple[Path, Path, list[str]]:
    """solo-017:将 zip 文件 + 解压内容保存到 REVIEW_DIR(隔离区)。

    写入两个产物:
    1. ``REVIEW_DIR/{stem}_{sha}.zip`` —— 原始 zip 文件(审计/再发布用);
    2. ``REVIEW_DIR/zip_{sha}/`` —— 解压后的目录(供 hot_reload_directory 加载)。

    Args:
        zip_content: zip 原始字节流。
        zip_filename: 上传时的原始文件名(用于命名 .zip)。
        sha_prefix: SHA256 前 8 位(避免命名冲突)。

    Returns:
        Tuple ``(zip_path, extract_dir, all_files)``:
        - ``zip_path``:保存的 .zip 文件路径;
        - ``extract_dir``:解压目录路径;
        - ``all_files``:解压产生的文件清单(相对 extract_dir 的相对路径)。
    """
    zip_path = _build_review_path(zip_filename, sha_prefix)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    zip_path.write_bytes(zip_content)

    extract_dir = _build_review_dir(sha_prefix)
    if extract_dir.exists():
        shutil.rmtree(extract_dir)
    extract_dir.mkdir(parents=True, exist_ok=True)

    all_files: list[str] = []
    with zipfile.ZipFile(io.BytesIO(zip_content)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            # 安全:再次校验路径(防止 zip slip 在保存阶段绕过)
            fname = info.filename
            _validate_zip_paths([fname])
            target = extract_dir / fname
            # 二次防护:确保 target 在 extract_dir 内
            try:
                target.resolve().relative_to(extract_dir.resolve())
            except ValueError as exc:
                raise ValueError(f"zip 路径逃逸解压目录: {fname}") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))
            all_files.append(fname)
    return zip_path, extract_dir, all_files


# ---------------- 审计日志(Phase 4.5) ----------------


def _submission_snapshot(row: PluginSubmission) -> dict[str, Any]:
    """构建提交记录快照(用于审计 ``before`` / ``after`` 对比)。

    仅提取与状态流转相关的关键字段(避免把 file_path / config_schema 等大字段
    全部塞进审计日志,保持审计 detail 紧凑可读)。
    """
    return {
        "name": row.name,
        "version": row.version,
        "type": row.type,
        "status": row.status,
        "author_email": row.author_email,
        "reviewer_id": str(row.reviewer_id) if row.reviewer_id else None,
        "published_plugin_name": row.published_plugin_name,
        "reject_reason": row.reject_reason or "",
        "reviewer_notes": row.reviewer_notes or "",
        "dependencies": list(row.dependencies or []),
    }


async def _write_plugin_audit(
    session: AsyncSession,
    *,
    actor: User,
    action: str,
    submission: PluginSubmission,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
    request: Request | None = None,
) -> None:
    """记录插件审核操作审计日志(归属操作者所在租户)。

    Phase 4.5:与 ``admin/routes.py`` 的 ``_write_admin_audit`` 保持一致的
    detail 结构(before/after/summary + extra),便于前端审计查看器统一渲染 diff。

    Args:
        actor: 操作者(super_admin 或 developer)。归属其所在租户。
        action: 动作名(不含 ``admin.`` 前缀,此处统一加 ``plugin.`` 前缀)。
        submission: 关联的提交记录(用于 resource_id)。
        before: 变更前快照(状态流转前的 ``_submission_snapshot``)。
        after: 变更后快照(状态流转后的 ``_submission_snapshot``)。
        extra: 额外字段(如 ``{"reason": "...", "dependency_check": {...}}``)。
        request: FastAPI 请求(用于提取客户端 IP,可空)。
    """
    ip = None
    if request is not None and request.client is not None:
        ip = request.client.host
    detail = build_audit_detail(before=before, after=after, extra=extra)
    session.add(
        AuditLog(
            tenant_id=actor.tenant_id,
            user_id=actor.id,
            action=f"plugin.{action}",
            resource_type="plugin_submission",
            resource_id=str(submission.id),
            detail=detail,
            ip=ip,
        )
    )
    # 审计日志随主操作在同一事务内提交,确保原子性(主操作回滚则审计也回滚)


# ---------------- 依赖检查(Phase 4.3) ----------------


def _detect_dependency_cycle(
    root: str,
    root_deps: list[str],
    registered: dict[str, PluginMetadata],
) -> list[str]:
    """DFS 检测从 ``root`` 出发(含 root 自身声明依赖)是否存在环。

    将待上传插件 ``root`` 临时并入依赖图(其依赖来自 ``root_deps``),
    其余节点的依赖来自已注册插件元数据 ``registered``。检测到环时返回
    环路径(首尾相同,如 ``[A, B, C, A]``),无环返回 ``[]``。

    缺失依赖(不在 registered 也不等于 root)不参与环检测 —— 它们已在
    ``missing`` 列出,无法构成实际环。
    """
    # 三色标记法:WHITE=未访问, GRAY=在当前 DFS 栈中, BLACK=已完成
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {}
    path: list[str] = []
    cycle: list[str] | None = None

    def deps_of(node: str) -> list[str]:
        if node == root:
            return list(root_deps)
        meta = registered.get(node)
        return list(meta.dependencies) if meta else []

    def dfs(u: str) -> bool:
        nonlocal cycle
        color[u] = GRAY
        path.append(u)
        for v in deps_of(u):
            # 仅在 root 或已注册节点间检测环(缺失依赖跳过)
            if v != root and v not in registered:
                continue
            c = color.get(v, WHITE)
            if c == GRAY:
                idx = path.index(v)
                cycle = path[idx:] + [v]
                return True
            if c == WHITE:
                if dfs(v):
                    return True
        path.pop()
        color[u] = BLACK
        return False

    dfs(root)
    return cycle or []


def _check_dependencies(
    name: str,
    version: str,
    dependencies: list[str],
    plugin_manager: PluginManager,
) -> dict[str, Any]:
    """检查插件依赖:缺失 / 自依赖 / 循环依赖,并附已注册依赖的版本信息。

    设计说明:
    - ``PluginMetadata.dependencies`` 是 ``list[str]`` 插件名(无版本约束),
      因此此处不做语义化版本冲突检测,改为提供「已注册依赖的当前版本」供
      审核员参考。
    - 检查结果仅作 **预警**,不阻断上传(缺失依赖可能也处于 pending 审核)。
    - 缺失依赖的循环检测被跳过(无法构成实际环)。

    Args:
        name: 待上传插件名。
        version: 待上传插件版本(语义化版本)。
        dependencies: 待上传插件声明的依赖名列表。
        plugin_manager: 插件管理器(读取已注册插件元数据)。

    Returns:
        含以下字段的字典:
        - ``missing``: 缺失的依赖名列表(未注册)。
        - ``self_dependency``: 是否自依赖(声明了自己)。
        - ``has_cycle``: 是否存在循环依赖。
        - ``cycle_path``: 环路径(无环为空列表)。
        - ``available``: 已注册依赖的 ``[{name, version}]``。
        - ``registered_count``: 当前已注册插件总数。
        - ``blocking``: 是否建议阻断审核(有自依赖或循环依赖)。
    """
    registered = plugin_manager.get_registered_metadata()
    result: dict[str, Any] = {
        "missing": [],
        "self_dependency": False,
        "has_cycle": False,
        "cycle_path": [],
        "available": [],
        "registered_count": len(registered),
        "blocking": False,
    }

    # 1. 自依赖检测
    if name in dependencies:
        result["self_dependency"] = True

    # 2. 缺失依赖 + 已注册依赖版本信息
    for dep in dependencies:
        if dep == name:
            continue  # 自依赖已记录
        meta = registered.get(dep)
        if meta is None:
            result["missing"].append(dep)
        else:
            result["available"].append({"name": dep, "version": meta.version})

    # 3. 循环依赖检测(仅当非自依赖且无缺失依赖阻断时检测)
    if not result["self_dependency"]:
        cycle = _detect_dependency_cycle(name, dependencies, registered)
        if cycle:
            result["has_cycle"] = True
            result["cycle_path"] = cycle

    # 4. 是否建议阻断审核(自依赖或循环依赖属于硬性错误)
    result["blocking"] = result["self_dependency"] or result["has_cycle"]
    return result


# ---------------- 端点 ----------------


@upload_router.post(
    "/upload",
    response_model=PluginUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_plugin(
    request: Request,
    file: UploadFile = File(..., description="插件 .py 单文件或 .zip 压缩包"),
    notes: str = Form("", description="提交说明"),
    actor: User = Depends(require_admin_or_developer),
    session: AsyncSession = Depends(get_db),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
) -> PluginUploadResponse:
    """上传插件包(.py 单文件或 .zip 压缩包)。

    流程:
    1. 校验扩展名(.py / .zip)与大小(≤10MB);
    2. 读取内容计算 SHA256;
    3. AST 静态扫描提取 ``PluginMetadata`` 字段(不执行代码);
       - .py:直接扫描源码;
       - .zip:解压扫描所有 .py 找主模块,附加 package_info;
    4. 依赖检查(Phase 4.3):缺失 / 自依赖 / 循环依赖 / 已注册依赖版本;
    5. 写入 REVIEW_DIR(隔离,不进入 sys.path);
       - .py:写入 ``{stem}_{sha}.py``;
       - .zip:写入 ``{stem}_{sha}.zip`` + 解压到 ``zip_{sha}/`` 目录;
    6. 落库 ``plugin_submissions`` 表(status=pending,含 ui_manifest / package_info);
    7. 返回 submission_id 与 dependency_check 供审核员参考。

    安全说明:
    - AST 解析仅提取字面量,不执行任何代码;
    - 上传文件存于 REVIEW_DIR,与 ``_DEFAULT_PLUGIN_DIRS`` 隔离,不被自动加载;
    - .zip 包有 zip slip 防护(禁止绝对路径 / ``..``)+ 文件数限制(≤50)+ 总大小限制(≤50MB);
    - 审核通过后才复制到 PUBLISHED_DIR 并 ``hot_reload`` / ``hot_reload_directory`` 加载。
    - 依赖检查仅作预警,不阻断上传(缺失依赖可能也处于 pending 审核)。

    solo-017(2026-07-26):新增 .zip 支持。
    """
    _ensure_dirs()

    # 1. 扩展名校验
    filename = file.filename or "unknown.py"
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_EXTS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                f"不支持的文件类型: {suffix}。"
                f"当前支持 .py 单文件 与 .zip 压缩包上传"
            ),
        )

    # 2. 读取内容 + 大小校验 + SHA256
    content = await file.read()
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"文件过大({len(content)} bytes),上限 {MAX_UPLOAD_SIZE} bytes(10MB)",
        )
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="空文件",
        )
    sha256 = _hash_file_content(content)
    sha_prefix = sha256[:8]

    # 3. AST 静态扫描提取元数据(分支:.py 单文件 / .zip 包)
    is_zip = suffix == ".zip"
    main_source = ""
    if is_zip:
        # zip 包:解压扫描找含 PluginMetadata 的主模块
        try:
            meta, main_source, main_filename, all_files = _extract_zip_metadata(content)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=safe_http_detail(exc, str(exc), context="plugin.upload.zip.parse"),
            ) from exc
        # 二次:对主模块源码做 H13 安全预检(审核 approve 时会再做一次)
        from plugins.manager import _validate_plugin_safety
        safe, violations = _validate_plugin_safety(main_source)
        if not safe:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "zip 内主模块未通过 H13 安全预检:"
                    + "; ".join(violations[:5])  # 最多展示 5 条
                ),
            )
    else:
        # .py 单文件:直接扫描
        try:
            source = content.decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001 - 解码失败极罕见
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=safe_http_detail(exc, "文件解码失败,请确认上传 UTF-8 编码的 .py 文件", context="plugin.upload.decode"),
            ) from exc
        meta = _extract_metadata_ast(source)
        main_source = source

    # 元数据关键字段校验:name 与 version 必填
    if not meta["name"] or not meta["version"]:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "AST 扫描未找到有效的 metadata = PluginMetadata(name=..., version=...)。"
                "请确保插件文件顶层声明 metadata 字段。"
            ),
        )

    # 4. 依赖检查(Phase 4.3):缺失 / 自依赖 / 循环依赖 / 已注册依赖版本
    dependency_check = _check_dependencies(
        meta["name"],
        meta["version"],
        list(meta["dependencies"] or []),
        plugin_manager,
    )
    if dependency_check["blocking"]:
        logger.warning(
            "插件 %s v%s 依赖检查发现阻断性问题: %s",
            meta["name"], meta["version"], dependency_check,
        )
    elif dependency_check["missing"]:
        logger.info(
            "插件 %s v%s 缺失依赖(仅预警): %s",
            meta["name"], meta["version"], dependency_check["missing"],
        )

    # 5. 写入 REVIEW_DIR(分支:.py 写文件 / .zip 写 zip + 解压目录)
    cleanup_paths: list[Path] = []
    if is_zip:
        try:
            zip_path, extract_dir, _ = _save_zip_to_review(content, filename, sha_prefix)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=safe_http_detail(exc, str(exc), context="plugin.upload.zip.save"),
            ) from exc
        cleanup_paths = [zip_path, extract_dir]
        # file_path 存解压目录路径(approve 时按此找主模块)
        review_path = extract_dir
    else:
        review_path = _build_review_path(filename, sha_prefix)
        review_path.parent.mkdir(parents=True, exist_ok=True)
        review_path.write_bytes(content)
        cleanup_paths = [review_path]

    # 6. 落库(含 solo-017 新增字段 ui_manifest / package_info)
    submission = PluginSubmission(
        name=meta["name"],
        version=meta["version"],
        type=str(meta["type"] or ""),
        description=meta["description"],
        author_display=meta["author"] or meta["display_name"],
        dependencies=list(meta["dependencies"] or []),
        config_schema=dict(meta["config_schema"] or {}),
        ui_manifest=list(meta.get("ui_manifest") or []),
        package_info=dict(meta.get("package_info") or {}),
        author_id=actor.id,
        author_email=actor.email,
        file_path=str(review_path),
        file_sha256=sha256,
        size_bytes=len(content),
        mime_type=file.content_type or "application/octet-stream",
        notes=notes,
        status=PluginSubmissionStatus.pending.value,
    )
    session.add(submission)
    try:
        await session.commit()
    except Exception as exc:  # noqa: BLE001 - 唯一约束冲突等
        await session.rollback()
        # 清理已写入的文件 / 目录,避免脏数据
        for p in cleanup_paths:
            try:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=safe_http_detail(exc, "落库失败(可能 (name, version) 已存在)", context="plugin.upload.persist"),
        ) from exc
    await session.refresh(submission)

    logger.info(
        "插件上传成功: name=%s version=%s package=%s sha256=%s submission_id=%s by=%s",
        submission.name, submission.version,
        "zip" if is_zip else "py", sha256[:16], submission.id, actor.email,
    )

    # Phase 4.5:审计日志(before=None 新建,after=提交快照)
    await _write_plugin_audit(
        session,
        actor=actor,
        action="upload",
        submission=submission,
        before=None,
        after=_submission_snapshot(submission),
        extra={
            "notes": notes,
            "file_sha256": sha256,
            "size_bytes": len(content),
            "dependency_check": dependency_check,
            "package_type": "zip" if is_zip else "py",
        },
        request=request,
    )
    await session.commit()

    return PluginUploadResponse(
        submission_id=str(submission.id),
        name=submission.name,
        version=submission.version,
        type=submission.type,
        status=submission.status,
        file_sha256=sha256,
        size_bytes=len(content),
        dependency_check=dependency_check,
    )


@upload_router.get("/submissions", response_model=PluginSubmissionListResponse)
async def list_submissions(
    status_filter: str | None = Query(
        None, alias="status", description="按状态筛选(pending/reviewing/approved/rejected/published/revoked)"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    actor: User = Depends(require_admin_or_developer),
    session: AsyncSession = Depends(get_db),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
) -> PluginSubmissionListResponse:
    """列出插件提交记录(分页 + 状态筛选)。

    ASO-3.1:鉴权放宽到 developer,但 developer 仅可见本人提交(``author_id = actor.id``),
    super_admin 可见全部(跨租户)。

    依赖检查结果(Phase 4.3)在读取时实时计算,反映当前已注册插件状态
    (而非上传时的快照),便于审核员看到最新依赖可用性。
    """
    stmt = select(PluginSubmission).order_by(PluginSubmission.submitted_at.desc())
    count_stmt = select(func.count()).select_from(PluginSubmission)
    if status_filter:
        stmt = stmt.where(PluginSubmission.status == status_filter)
        count_stmt = count_stmt.where(PluginSubmission.status == status_filter)
    # developer 仅可见本人提交,super_admin 可见全部
    if actor.role == Role.developer:
        stmt = stmt.where(PluginSubmission.author_id == actor.id)
        count_stmt = count_stmt.where(PluginSubmission.author_id == actor.id)

    total = (await session.execute(count_stmt)).scalar_one()

    stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    rows = (await session.execute(stmt)).scalars().all()
    # 批量计算依赖检查(读取已注册元数据一次,复用于所有行)
    items = [
        PluginSubmissionRead.from_orm_row(
            r,
            dependency_check=_check_dependencies(
                r.name, r.version, list(r.dependencies or []), plugin_manager
            ),
        )
        for r in rows
    ]
    return PluginSubmissionListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )


@upload_router.get("/submissions/{submission_id}", response_model=PluginSubmissionRead)
async def get_submission(
    submission_id: uuid.UUID,
    actor: User = Depends(require_admin_or_developer),
    session: AsyncSession = Depends(get_db),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
) -> PluginSubmissionRead:
    """获取提交详情(含 AST 提取的元数据与 config_schema)。

    ASO-3.1:developer 仅可查本人提交;查询他人提交返回 404(不暴露存在性)。

    依赖检查结果(Phase 4.3)在读取时实时计算,反映当前已注册插件状态。
    """
    row = await session.get(PluginSubmission, submission_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"提交记录不存在: {submission_id}",
        )
    # developer 越权访问他人提交 → 404
    if actor.role == Role.developer and row.author_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"提交记录不存在: {submission_id}",
        )
    return PluginSubmissionRead.from_orm_row(
        row,
        dependency_check=_check_dependencies(
            row.name, row.version, list(row.dependencies or []), plugin_manager
        ),
    )


@upload_router.post(
    "/submissions/{submission_id}/review",
    response_model=PluginSubmissionActionResponse,
)
async def start_review(
    submission_id: uuid.UUID,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> PluginSubmissionActionResponse:
    """认领审核:status pending → reviewing。

    同一记录可被多个管理员同时认领(不锁定),实际生产可加乐观锁。
    """
    row = await session.get(PluginSubmission, submission_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"提交记录不存在: {submission_id}",
        )
    if row.status != PluginSubmissionStatus.pending.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"当前状态 {row.status} 不允许进入审核(仅 pending 可进入)",
        )
    before = _submission_snapshot(row)  # Phase 4.5:变更前快照
    row.status = PluginSubmissionStatus.reviewing.value
    row.reviewer_id = admin.id
    row.reviewed_at = datetime.now(timezone.utc)
    after = _submission_snapshot(row)  # Phase 4.5:变更后快照
    await _write_plugin_audit(
        session,
        actor=admin,
        action="review.start",
        submission=row,
        before=before,
        after=after,
        extra={"reviewer_email": admin.email},
        request=request,
    )
    await session.commit()
    return PluginSubmissionActionResponse(
        submission_id=str(row.id),
        status=row.status,
        message=f"已进入审核态(认领人: {admin.email})",
    )


@upload_router.post(
    "/submissions/{submission_id}/approve",
    response_model=PluginSubmissionActionResponse,
)
async def approve_submission(
    submission_id: uuid.UUID,
    request: Request,
    reviewer_notes: str = Form("", description="审核备注"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
) -> PluginSubmissionActionResponse:
    """审核通过 → 发布 → hot_reload 加载。

    流程:
    1. 校验状态(reviewing 或 approved);
    2. 复制 REVIEW_DIR 文件到 PUBLISHED_DIR(plugins/external);
    3. 调用 ``PluginManager.hot_reload`` 加载插件实例;
    4. status=published,记录 published_plugin_name。
    """
    row = await session.get(PluginSubmission, submission_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"提交记录不存在: {submission_id}",
        )
    allowed = {PluginSubmissionStatus.reviewing.value, PluginSubmissionStatus.approved.value}
    if row.status not in allowed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"当前状态 {row.status} 不允许通过审核(需 reviewing 或 approved)",
        )
    before = _submission_snapshot(row)  # Phase 4.5:变更前快照

    # 依赖检查(Phase 4.3):自依赖 / 循环依赖属于硬性错误,阻断发布
    dep_check = _check_dependencies(
        row.name, row.version, list(row.dependencies or []), plugin_manager
    )
    if dep_check["blocking"]:
        reason_parts = []
        if dep_check["self_dependency"]:
            reason_parts.append(f"自依赖(插件 {row.name} 声明了自身作为依赖)")
        if dep_check["has_cycle"]:
            reason_parts.append(
                f"循环依赖(路径: {' → '.join(dep_check['cycle_path'])})"
            )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "依赖检查未通过,已阻断发布:" + "; ".join(reason_parts)
                + "。请修正 metadata.dependencies 后重新上传。"
            ),
        )
    if dep_check["missing"]:
        # 缺失依赖仅警告不阻断(可能正在并行审核),但记录到日志供追溯
        logger.warning(
            "插件 %s v%s 发布时缺失依赖(已放行): %s",
            row.name, row.version, dep_check["missing"],
        )

    _ensure_dirs()
    review_path = Path(row.file_path)
    # solo-017:zip 包以目录形式存在(review_path 是 extract_dir);
    # .py 单文件以文件形式存在。统一校验存在性,具体类型在分支处理。
    if not review_path.exists():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"审核文件丢失: {review_path}",
        )

    # solo-017:依据 package_info.package_type 判定 zip vs py(优先),
    # 兼容回退到 path 类型判断(防 package_info 缺失)
    package_info = dict(row.package_info or {})
    is_zip = package_info.get("package_type") == "zip" or review_path.is_dir()

    sha_prefix = row.file_sha256[:8]
    plugin_name: str | None = None
    published_path: Path  # 用于审计日志

    if is_zip:
        # zip 包:复制整个解压目录到 PUBLISHED_DIR/{name}_{version}_{sha}/
        published_dirname = _published_dirname(row.name, row.version, sha_prefix)
        published_path = PUBLISHED_DIR / published_dirname
        # 若旧目录残留(同 sha 重复发布)先清空,避免脏文件
        if published_path.exists():
            shutil.rmtree(published_path, ignore_errors=True)
        shutil.copytree(review_path, published_path)
        # 调用 hot_reload_directory 加载多文件插件
        try:
            plugin_name = await plugin_manager.hot_reload_directory(
                str(published_path), config=None
            )
        except Exception as exc:  # noqa: BLE001 - 隔离降级
            logger.exception("审核通过但 hot_reload_directory 失败: %s", exc)
            plugin_name = None
    else:
        # .py 单文件:复制文件 + hot_reload
        if not review_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"审核文件丢失或非文件: {review_path}",
            )
        published_name = _published_filename(row.name, row.version, sha_prefix)
        published_path = PUBLISHED_DIR / published_name
        shutil.copy2(review_path, published_path)
        try:
            plugin_name = await plugin_manager.hot_reload(
                str(published_path), config=None
            )
        except Exception as exc:  # noqa: BLE001 - hot_reload 内部已隔离,但仍兜底
            logger.exception("审核通过但 hot_reload 失败: %s", exc)
            plugin_name = None

    # 3. 更新状态
    row.status = PluginSubmissionStatus.published.value
    row.reviewer_id = admin.id
    row.reviewed_at = datetime.now(timezone.utc)
    row.reviewer_notes = reviewer_notes
    row.published_plugin_name = plugin_name
    after = _submission_snapshot(row)  # Phase 4.5:变更后快照
    await _write_plugin_audit(
        session,
        actor=admin,
        action="approve",
        submission=row,
        before=before,
        after=after,
        extra={
            "reviewer_email": admin.email,
            "reviewer_notes": reviewer_notes,
            "published_path": str(published_path),
            "package_type": "zip" if is_zip else "py",
            "hot_reload_ok": plugin_name is not None,
            "dependency_check": dep_check,
        },
        request=request,
    )
    await session.commit()

    msg = (
        f"已发布并加载(运行实例: {plugin_name})"
        if plugin_name
        else "已发布但 hot_reload 未返回运行实例(查看后端日志)"
    )
    logger.info(
        "插件审核通过: name=%s version=%s package=%s plugin_name=%s by=%s",
        row.name, row.version, "zip" if is_zip else "py", plugin_name, admin.email,
    )
    return PluginSubmissionActionResponse(
        submission_id=str(row.id),
        status=row.status,
        published_plugin_name=plugin_name,
        message=msg,
    )


@upload_router.post(
    "/submissions/{submission_id}/reject",
    response_model=PluginSubmissionActionResponse,
)
async def reject_submission(
    submission_id: uuid.UUID,
    payload: RejectPayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> PluginSubmissionActionResponse:
    """审核拒绝(附 reason + reviewer_notes)。

    拒绝后保留 REVIEW_DIR 文件供追溯,但状态置为 rejected 不再可审核。
    """
    row = await session.get(PluginSubmission, submission_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"提交记录不存在: {submission_id}",
        )
    allowed = {PluginSubmissionStatus.pending.value, PluginSubmissionStatus.reviewing.value}
    if row.status not in allowed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"当前状态 {row.status} 不允许拒绝(需 pending 或 reviewing)",
        )
    before = _submission_snapshot(row)  # Phase 4.5:变更前快照
    row.status = PluginSubmissionStatus.rejected.value
    row.reviewer_id = admin.id
    row.reviewed_at = datetime.now(timezone.utc)
    row.reject_reason = payload.reason
    row.reviewer_notes = payload.reviewer_notes
    after = _submission_snapshot(row)  # Phase 4.5:变更后快照
    await _write_plugin_audit(
        session,
        actor=admin,
        action="reject",
        submission=row,
        before=before,
        after=after,
        extra={
            "reviewer_email": admin.email,
            "reason": payload.reason,
            "reviewer_notes": payload.reviewer_notes,
        },
        request=request,
    )
    await session.commit()
    logger.info(
        "插件审核拒绝: name=%s version=%s reason=%s by=%s",
        row.name, row.version, payload.reason, admin.email,
    )
    return PluginSubmissionActionResponse(
        submission_id=str(row.id),
        status=row.status,
        message=f"已拒绝: {payload.reason}",
    )


@upload_router.post(
    "/submissions/{submission_id}/revoke",
    response_model=PluginSubmissionActionResponse,
)
async def revoke_submission(
    submission_id: uuid.UUID,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
) -> PluginSubmissionActionResponse:
    """撤回已发布插件(hot_unload + 文件删除)。

    流程:
    1. 校验状态 published;
    2. 调用 ``PluginManager.hot_unload`` 卸载运行实例;
    3. 删除 PUBLISHED_DIR 中对应文件;
    4. status=revoked。
    """
    row = await session.get(PluginSubmission, submission_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"提交记录不存在: {submission_id}",
        )
    if row.status != PluginSubmissionStatus.published.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"当前状态 {row.status} 不允许撤回(需 published)",
        )
    before = _submission_snapshot(row)  # Phase 4.5:变更前快照

    # 1. hot_unload 卸载
    plugin_name = row.published_plugin_name
    hot_unload_ok = True
    if plugin_name:
        try:
            ok = await plugin_manager.hot_unload(plugin_name)
            if not ok:
                hot_unload_ok = False
                logger.warning("hot_unload 返回 False: %s", plugin_name)
        except Exception as exc:  # noqa: BLE001 - 卸载失败不阻断状态变更
            hot_unload_ok = False
            logger.exception("hot_unload 异常(继续清理文件): %s", exc)

    # 2. 删除 PUBLISHED_DIR 文件 / 目录(solo-017:zip 包是目录,需 rmtree)
    sha_prefix = row.file_sha256[:8]
    package_info = dict(row.package_info or {})
    # 判定发布路径类型:zip 包为目录,.py 单文件为文件;兼容回退用 path 类型
    is_zip = package_info.get("package_type") == "zip"
    if is_zip:
        published_dirname = _published_dirname(row.name, row.version, sha_prefix)
        published_path = PUBLISHED_DIR / published_dirname
    else:
        published_name = _published_filename(row.name, row.version, sha_prefix)
        published_path = PUBLISHED_DIR / published_name
    file_deleted = True
    try:
        if published_path.is_dir():
            shutil.rmtree(published_path, ignore_errors=True)
        else:
            published_path.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001
        file_deleted = False
        logger.warning("删除已发布文件失败(已忽略): %s | %s", published_path, exc)

    # 3. 更新状态(保留 published_plugin_name 供审计追溯)
    row.status = PluginSubmissionStatus.revoked.value
    row.reviewer_id = admin.id
    row.reviewed_at = datetime.now(timezone.utc)
    after = _submission_snapshot(row)  # Phase 4.5:变更后快照
    await _write_plugin_audit(
        session,
        actor=admin,
        action="revoke",
        submission=row,
        before=before,
        after=after,
        extra={
            "reviewer_email": admin.email,
            "plugin_name": plugin_name,
            "hot_unload_ok": hot_unload_ok,
            "file_deleted": file_deleted,
            "published_path": str(published_path),
        },
        request=request,
    )
    await session.commit()
    logger.info(
        "插件已撤回: name=%s version=%s plugin_name=%s by=%s",
        row.name, row.version, plugin_name, admin.email,
    )
    return PluginSubmissionActionResponse(
        submission_id=str(row.id),
        status=row.status,
        published_plugin_name=plugin_name,
        message=f"已撤回(运行实例 {plugin_name or '无'} 已卸载,文件已删除)",
    )


__all__ = [
    "upload_router",
    "REVIEW_DIR",
    "PUBLISHED_DIR",
    "PluginSubmissionRead",
    "PluginSubmissionListResponse",
    "PluginUploadResponse",
    "PluginSubmissionActionResponse",
]
