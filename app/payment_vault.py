"""Owner-facing payment credential vault (env-file pattern). Never commit secrets.

Writes KEY=VALUE lines to CRM_PAYMENT_SECRETS_PATH and applies them to os.environ
for the running API process. Live money stays gated by ROBOKASSA_LIVE_READY /
YOOKASSA sandbox policy — this module never flips live gates.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

ALLOWED_KEYS = {
    "ROBOKASSA_LOGIN",
    "ROBOKASSA_TEST",
    "ROBOKASSA_TEST_PASSWORD1",
    "ROBOKASSA_TEST_PASSWORD2",
    "ROBOKASSA_PASSWORD1",
    "ROBOKASSA_PASSWORD2",
    "ROBOKASSA_HASH",
    "ROBOKASSA_RECEIPT_TAX",
    "ROBOKASSA_RECEIPT_SNO",
    "YOOKASSA_ENABLED",
    "YOOKASSA_RECEIPT_MODE",
    "YOOKASSA_VAT_CODE",
    "YOOKASSA_RETURN_URL",
    "YOOKASSA_SHOP_ID",
    "YOOKASSA_SECRET_KEY",
    "YOOKASSA_WEBHOOK_SECRET",
}

# Non-secret knobs staff may set from UI without treating as credentials.
PUBLIC_KEYS = {
    "ROBOKASSA_TEST",
    "ROBOKASSA_HASH",
    "ROBOKASSA_RECEIPT_TAX",
    "ROBOKASSA_RECEIPT_SNO",
    "YOOKASSA_ENABLED",
    "YOOKASSA_RECEIPT_MODE",
    "YOOKASSA_VAT_CODE",
    "YOOKASSA_RETURN_URL",
}

SECRET_KEYS = ALLOWED_KEYS - PUBLIC_KEYS

_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def secrets_path() -> Path:
    raw = (os.getenv("CRM_PAYMENT_SECRETS_PATH") or "").strip()
    if raw:
        return Path(raw)
    # Dev/test default under cwd; production sets explicit path (e.g. /run/voronka/payment-secrets.env).
    return Path(os.getenv("CRM_PAYMENT_SECRETS_DEFAULT", ".voronka-payment-secrets.env"))


def load_into_environ(*, force: bool = False) -> dict[str, bool]:
    """Load vault file into os.environ.

    Default: fill empty keys only (compose/process env wins).
    force=True: make process env match the vault file for ALLOWED_KEYS — overlay
    present keys and unset keys that were removed from the file (multi-worker
    revoke). If the vault file is missing/empty, force does not wipe compose env.
    Never invent ROBOKASSA_LIVE_READY — it is not an ALLOWED_KEYS entry.
    """
    present: dict[str, bool] = {k: bool(os.getenv(k)) for k in ALLOWED_KEYS}
    path = secrets_path()
    if not path.is_file():
        return present
    vault_map = read_vault_map()
    if force:
        for key in ALLOWED_KEYS:
            if key in vault_map:
                os.environ[key] = vault_map[key]
            else:
                os.environ.pop(key, None)
            present[key] = bool(os.environ.get(key))
        return present
    if not vault_map:
        return present
    for key, value in vault_map.items():
        if key not in ALLOWED_KEYS:
            continue
        if key not in os.environ or os.environ.get(key) == "":
            os.environ[key] = value
        present[key] = bool(os.environ.get(key))
    return present


def ensure_runtime(*, force: bool = True) -> dict[str, bool]:
    """CRM-R9: call before pay-link / ResultURL / ЮKassa webhook / status / ping."""
    return load_into_environ(force=force)


def read_vault_map() -> dict[str, str]:
    path = secrets_path()
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key in ALLOWED_KEYS:
            out[key] = value
    return out


def apply_updates(updates: dict[str, str | None]) -> dict[str, bool]:
    """Merge updates into vault + environ. Empty string / None clears a key.

    Returns presence map (never secret values).
    """
    # Validate the WHOLE update before changing either process state or the file.
    for key, value in updates.items():
        if key not in ALLOWED_KEYS or not _KEY_RE.match(key):
            raise ValueError(f"Недопустимый ключ: {key}")
        if value is None or not str(value).strip():
            continue
        text = str(value).strip()
        if any(c in str(value) for c in ("\n", "\r", "\x00")):
            raise ValueError("Значение не должно содержать переносов строк")
        if key in {"ROBOKASSA_TEST", "YOOKASSA_ENABLED"} and text not in {"0", "1"}:
            raise ValueError(f"{key} должен быть 0 или 1")
        if key == "YOOKASSA_RECEIPT_MODE" and text not in {"provider", "external", "not_required"}:
            raise ValueError("Неизвестный способ формирования чеков")
        if key == "YOOKASSA_VAT_CODE" and text not in {str(i) for i in range(1, 13)}:
            raise ValueError("Неверный код ставки НДС")
        if key == "YOOKASSA_SHOP_ID" and not re.fullmatch(r"[0-9]+",text):
            raise ValueError("Shop ID должен содержать только цифры, без подписи AgentID или shopId")
        if key == "YOOKASSA_SECRET_KEY" and (not text.isascii() or any(c.isspace() for c in text) or chr(92) in text):
            raise ValueError("Вставьте оригинальный API-ключ без пробелов, кириллицы и обратных слешей; не экранируйте подчёркивания")
        if key == "YOOKASSA_RETURN_URL":
            from urllib.parse import urlsplit
            parsed = urlsplit(text)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("Адрес возврата должен быть HTTPS-ссылкой")
    current = read_vault_map()
    # Seed from live environ so UI edits don't wipe keys only present in compose env.
    for key in ALLOWED_KEYS:
        if key not in current and os.getenv(key):
            current[key] = os.environ[key]
    for key, value in updates.items():
        if key not in ALLOWED_KEYS or not _KEY_RE.match(key):
            raise ValueError(f"Недопустимый ключ: {key}")
        if value is None or str(value).strip() == "":
            current.pop(key, None)
            continue
        # Never allow UI to flip live Robokassa gate.
        if key == "ROBOKASSA_LIVE_READY":
            raise ValueError("ROBOKASSA_LIVE_READY нельзя менять из CRM")
        text = str(value).strip()
        if key in {"ROBOKASSA_TEST", "YOOKASSA_ENABLED"} and text not in {"0", "1"}:
            raise ValueError(f"{key} должен быть 0 или 1")
        current[key] = text

    path = secrets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Voronka payment secrets — managed by CRM UI. Do not commit.", ""]
    for key in sorted(current):
        lines.append(f"{key}={current[key]}")
    import secrets
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    for key in ALLOWED_KEYS:
        if key in current:
            os.environ[key] = current[key]
        else:
            os.environ.pop(key, None)
    return {k: bool(os.getenv(k)) for k in ALLOWED_KEYS}


def presence() -> dict[str, bool]:
    load_into_environ()
    return {k: bool(os.getenv(k)) for k in ALLOWED_KEYS}
