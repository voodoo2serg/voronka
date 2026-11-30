"""Fernet sealed box for CRM Connection Vault secrets.

Never log or return plaintext. Key from CRM_SECRETS_FERNET_KEY (url-safe
base64 32-byte key) or auto-persisted file at CRM_SECRETS_FERNET_KEY_PATH.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

_fernet: Fernet | None = None


def _key_path() -> Path:
    raw = (os.getenv("CRM_SECRETS_FERNET_KEY_PATH") or "").strip()
    if raw:
        return Path(raw)
    return Path(os.getenv("CRM_SECRETS_FERNET_KEY_DEFAULT", ".voronka-fernet.key"))


def _load_or_create_key() -> bytes:
    explicit = (os.getenv("CRM_SECRETS_FERNET_KEY") or "").strip()
    if explicit:
        return explicit.encode("ascii")
    path = _key_path()
    persistent = os.getenv("CRM_SECRETS_REQUIRE_PERSISTENT", "0") == "1"
    if persistent and not path.is_absolute():
        raise HTTPException(503, "Укажите постоянное хранилище ключа подключений")
    if path.is_file():
        return path.read_text(encoding="utf-8").strip().encode("ascii")
    legacy = Path(".voronka-fernet.key")
    # Preserve a pre-existing key; never replace encrypted history with a fresh key.
    if persistent and legacy.is_file() and legacy.resolve() != path.resolve():
        key = legacy.read_bytes().strip()
        Fernet(key)
    else:
        if persistent:
            from sqlalchemy import select
            from app.db import Session
            from app.crm_models import ConnectionVault
            from app.backup_models import BackupPlan
            with Session() as db:
                if db.scalar(select(ConnectionVault.id).where(ConnectionVault.secrets_blob.is_not(None),
                        ConnectionVault.secrets_blob != "").limit(1)) or db.scalar(select(BackupPlan.id).where(
                        BackupPlan.secrets_blob.is_not(None),BackupPlan.secrets_blob != '').limit(1)):
                    raise HTTPException(503, "Нужен прежний ключ подключений; восстановите его из закрытой копии")
        key = Fernet.generate_key()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd,temporary=tempfile.mkstemp(prefix='.fernet-',dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.chmod(temporary,0o600)
            handle.write(key + bytes([10]))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            # Publish a complete key without replacing a concurrent creator's key.
            os.link(temporary,path)
        except FileExistsError:
            key = path.read_bytes().strip()
    finally:
        Path(temporary).unlink(missing_ok=True)
    Fernet(key)

    return key


def reset_fernet_cache() -> None:
    """Test helper — drop cached Fernet after env changes."""
    global _fernet
    _fernet = None


def get_fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_load_or_create_key())
    return _fernet


def last4(plain: str | None) -> str | None:
    if plain is None:
        return None
    text = str(plain)
    if not text:
        return None
    return text[-4:] if len(text) >= 4 else text


def mask_display(plain: str | None) -> str | None:
    """UI mask like ••••xYz9 — never the full secret."""
    tip = last4(plain)
    if tip is None:
        return None
    return f"••••{tip}"


def encrypt_mapping(secrets: dict[str, str]) -> str:
    payload = json.dumps({k: str(v) for k, v in secrets.items() if v is not None and str(v) != ""}, ensure_ascii=False)
    return get_fernet().encrypt(payload.encode("utf-8")).decode("ascii")


def decrypt_mapping(blob: str | None) -> dict[str, str]:
    if not blob:
        return {}
    try:
        raw = get_fernet().decrypt(blob.encode("ascii"))
    except (InvalidToken, ValueError, TypeError):
        raise HTTPException(503, "Ключ подключений не подходит; восстановите прежний ключ") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(503, "Повреждены настройки подключения; требуется восстановление") from None
    if not isinstance(data, dict):
        raise HTTPException(503, "Повреждены настройки подключения; требуется восстановление")
    return {str(k): str(v) for k, v in data.items() if v is not None and str(v) != ""}


def masks_from_secrets(secrets: dict[str, str]) -> dict[str, str]:
    return {k: mask_display(v) for k, v in secrets.items() if mask_display(v)}


def fingerprint(plain: str) -> str:
    """Stable non-reversible short fingerprint for dual-read dedupe (not a secret)."""
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()[:16]


def derive_dev_key_from_seed(seed: str) -> str:
    """Deterministic Fernet key for tests (not for production)."""
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")
