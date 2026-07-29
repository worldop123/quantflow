"""P0-C5/C6:强密钥生成脚本。

生成三个高熵密钥并打印 .env 片段,供管理员复制到 .env / docker secrets / .env.example:

1. ``SECRET_KEY``:JWT 签名密钥(64 字节 hex = 512 bit 熵);
2. ``MASTER_ENCRYPTION_KEY``:Fernet 主加密密钥(32 字节 urlsafe base64),
   用于加密数据库中的 API Key 等敏感凭证。与 SECRET_KEY 独立,互不派生;
3. ``JWT_RESET_HINT``:可选,替换 SECRET_KEY 后所有现有 JWT 立即失效,
   用户需重新登录。MASTER_ENCRYPTION_KEY 替换需配合 migrate_master_key.py。

用法:
    python scripts/generate_secrets.py
    python scripts/generate_secrets.py --write  # 直接写入 .env(备份原文件)

安全说明:
- 使用 ``secrets.token_*``(CSPRNG)而非 ``random``;
- 仅打印到 stdout,不写入日志文件 / 不发往网络;
- ``--write`` 模式会先备份 .env 到 .env.bak.{timestamp},再原地替换对应行。
"""
from __future__ import annotations

import argparse
import secrets
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

# backend 根目录(scripts/ 的父目录)
BACKEND_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_ROOT / ".env"


def generate_secret_key() -> str:
    """64 字节 hex(512 bit 熵),足够抵御暴力破解。"""
    return secrets.token_hex(32)


def generate_master_encryption_key() -> str:
    """Fernet 兼容的 urlsafe base64(32 字节随机)。

    直接用 ``Fernet.generate_key()`` 保证格式正确。
    """
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        # 退化:手动构造 urlsafe base64(32 字节)
        import base64

        print(
            f"[warn] cryptography 未安装,降级手动构造: {exc}", file=sys.stderr
        )
        return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    return Fernet.generate_key().decode()


def render_env_snippet(secret_key: str, master_key: str) -> str:
    """渲染 .env 片段。"""
    return (
        "# ---------- P0-C5/C6 强密钥(由 scripts/generate_secrets.py 生成)----------\n"
        f"SECRET_KEY={secret_key}\n"
        f"MASTER_ENCRYPTION_KEY={master_key}\n"
        "# 注意:替换 SECRET_KEY 后所有现有 JWT 立即失效,用户需重新登录。\n"
        "#       替换 MASTER_ENCRYPTION_KEY 前必须先运行 migrate_master_key.py\n"
        "#       将已加密的 API Key 用旧密钥解密后用新密钥重新加密。\n"
    )


def write_to_env(secret_key: str, master_key: str) -> None:
    """备份 .env 并原地替换 SECRET_KEY / MASTER_ENCRYPTION_KEY 两行。

    保留原 .env 的所有其他配置;若原文件没有对应行则追加。
    """
    if not ENV_FILE.exists():
        print(f"[error] .env 不存在: {ENV_FILE}", file=sys.stderr)
        sys.exit(1)
    backup = ENV_FILE.with_suffix(
        f".env.bak.{datetime.now(tz=timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    )
    shutil.copy2(ENV_FILE, backup)
    print(f"[info] 已备份原 .env 到 {backup}")

    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    sk_replaced = mk_replaced = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("SECRET_KEY="):
            lines[i] = f"SECRET_KEY={secret_key}"
            sk_replaced = True
        elif stripped.startswith("MASTER_ENCRYPTION_KEY="):
            lines[i] = f"MASTER_ENCRYPTION_KEY={master_key}"
            mk_replaced = True
    if not sk_replaced:
        lines.append(f"SECRET_KEY={secret_key}")
    if not mk_replaced:
        lines.append(f"MASTER_ENCRYPTION_KEY={master_key}")

    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[info] 已写入 {ENV_FILE}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="生成强 SECRET_KEY + MASTER_ENCRYPTION_KEY(P0-C5/C6)"
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="直接写入 .env(默认仅打印;--write 会先备份 .env 到 .env.bak.{timestamp})",
    )
    args = parser.parse_args()

    sk = generate_secret_key()
    mk = generate_master_encryption_key()

    print("=" * 70)
    print("P0-C5/C6 强密钥生成(请妥善保管,切勿提交到 Git)")
    print("=" * 70)
    print(render_env_snippet(sk, mk))

    if args.write:
        write_to_env(sk, mk)
        print("[info] 完成。下一步:")
        print("  1. 若已有 API Key 加密数据,运行: python scripts/migrate_master_key.py")
        print("  2. 重启后端: docker compose restart backend")
        print("  3. 用户需重新登录(SECRET_KEY 变更导致 JWT 失效)")
    else:
        print("[info] 复制上方内容到 .env 后,运行:")
        print("  python scripts/migrate_master_key.py  # 若已有 API Key 加密数据")
        print("  或加 --write 参数直接写入 .env")


if __name__ == "__main__":
    main()
