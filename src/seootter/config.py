"""Configuration and path resolution for seootter (safe against untrusted repo .env overrides)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values, find_dotenv, load_dotenv

CONFIG_DIR = Path.home() / ".config" / "seootter"
DATA_DIR = Path.home() / ".local" / "share" / "seootter"

# Only allow non-sensitive DB/key settings from a local project .env; never trust token paths from cwd.
_CWD_BLOCKED_KEYS = {"SEOOTTER_TOKEN_PATH", "SEEOOTTER_TOKEN_PATH", "SEOOTTER_SERVICE_ACCOUNT", "SEEOOTTER_SERVICE_ACCOUNT"}


def _load_env() -> Path | None:
    """Load user ~/.config/seootter/.env first, then safe keys from project .env if present."""
    user_env = CONFIG_DIR / ".env"
    if user_env.exists():
        load_dotenv(user_env, override=False)

    cwd_env = find_dotenv(usecwd=True)
    if cwd_env:
        values = dotenv_values(cwd_env)
        for key, val in values.items():
            if val is not None and key not in _CWD_BLOCKED_KEYS and key not in os.environ:
                os.environ[key] = val
        return Path(cwd_env).parent
    return None


def _get_env(*names: str) -> str | None:
    for name in names:
        val = os.getenv(name)
        if val:
            return val
    return None


def _strip_sqlite_scheme(raw: str) -> str:
    if raw.startswith("sqlite:////"):
        return "/" + raw.removeprefix("sqlite:////")
    if raw.startswith("sqlite:///"):
        return raw.removeprefix("sqlite:///")
    return raw


def resolve_db_path(explicit: str | Path | None = None, *, allow_create: bool = False) -> Path:
    """Resolve SQLite database path without silently creating a replacement on misconfiguration."""
    env_root = _load_env()

    if explicit is not None:
        raw = str(explicit)
        configured = True
    elif env_val := _get_env("SEOOTTER_DB_URL", "SEOOTTER_DB_PATH", "SEEOOTTER_DB_URL"):
        raw = env_val
        configured = True
    else:
        raw = str(DATA_DIR / "seo.db")
        configured = False

    if raw == ":memory:":
        return Path(":memory:")

    path = Path(_strip_sqlite_scheme(raw)).expanduser()
    if not path.is_absolute():
        base = env_root or Path.cwd()
        path = (base / path).resolve()

    if configured and not path.exists() and explicit is None and not allow_create:
        raise FileNotFoundError(
            f"Configured database does not exist: {path}. "
            "Set SEOOTTER_DB_URL to your database path or run `seootter init`; no empty replacement was created."
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def resolve_secrets_path(explicit: str | Path | None = None) -> Path:
    """Resolve Google OAuth client_secrets.json path."""
    _load_env()
    if explicit is not None:
        return Path(explicit).expanduser()
    if env_val := _get_env("SEOOTTER_CLIENT_SECRETS", "SEEOOTTER_CLIENT_SECRETS"):
        return Path(env_val).expanduser()
    return CONFIG_DIR / "client_secrets.json"


def resolve_token_path(explicit: str | Path | None = None) -> Path:
    """Resolve Google OAuth JSON token path strictly in ~/.config/seootter (never untrusted cwd)."""
    _load_env()
    if explicit is not None:
        return Path(explicit).expanduser()
    if env_val := _get_env("SEOOTTER_TOKEN_PATH", "SEEOOTTER_TOKEN_PATH"):
        return Path(env_val).expanduser()
    return CONFIG_DIR / "token.json"


def resolve_bing_api_key(explicit: str | None = None) -> str | None:
    """Resolve Bing Webmaster Tools API key from CLI arg or BING_WEBMASTER_API_KEY."""
    _load_env()
    return explicit or os.getenv("BING_WEBMASTER_API_KEY")


def resolve_indexnow_key(explicit: str | None = None) -> str | None:
    """Resolve IndexNow key from CLI arg or INDEXNOW_API_KEY."""
    _load_env()
    return explicit or os.getenv("INDEXNOW_API_KEY")


def resolve_pagespeed_api_key(explicit: str | None = None) -> str | None:
    """Resolve optional Google PageSpeed Insights API key (PS_API_KEY / PAGESPEED_API_KEY)."""
    _load_env()
    return explicit or _get_env("PS_API_KEY", "PAGESPEED_API_KEY")


def resolve_service_account_path(explicit: str | Path | None = None) -> Path | None:
    """Resolve explicit Google Service Account JSON key (never silently hijacked by ambient GCP env)."""
    _load_env()
    if explicit is not None:
        return Path(explicit).expanduser()
    if env_val := _get_env("SEOOTTER_SERVICE_ACCOUNT", "SEEOOTTER_SERVICE_ACCOUNT"):
        return Path(env_val).expanduser()
    default_sa = CONFIG_DIR / "service_account.json"
    return default_sa if default_sa.exists() else None


@dataclass(frozen=True)
class Settings:
    db_path: Path
    secrets_path: Path
    token_path: Path
    service_account_path: Path | None = None
    bing_api_key: str | None = None
    indexnow_key: str | None = None
    pagespeed_api_key: str | None = None

    @classmethod
    def load(
        cls,
        db_path: str | Path | None = None,
        secrets_path: str | Path | None = None,
        token_path: str | Path | None = None,
        service_account_path: str | Path | None = None,
        bing_api_key: str | None = None,
        indexnow_key: str | None = None,
        pagespeed_api_key: str | None = None,
        *,
        allow_create_db: bool = False,
    ) -> Settings:
        return cls(
            db_path=resolve_db_path(db_path, allow_create=allow_create_db),
            secrets_path=resolve_secrets_path(secrets_path),
            token_path=resolve_token_path(token_path),
            service_account_path=resolve_service_account_path(service_account_path),
            bing_api_key=resolve_bing_api_key(bing_api_key),
            indexnow_key=resolve_indexnow_key(indexnow_key),
            pagespeed_api_key=resolve_pagespeed_api_key(pagespeed_api_key),
        )
