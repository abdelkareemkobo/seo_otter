"""Configuration and path resolution for seootter."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

CONFIG_DIR = Path.home() / ".config" / "seootter"
DATA_DIR = Path.home() / ".local" / "share" / "seootter"


def _load_env() -> Path | None:
    """Load project .env if present, then fall back to ~/.config/seootter/.env."""
    cwd_env = find_dotenv(usecwd=True)
    if cwd_env:
        load_dotenv(cwd_env, override=False)
        env_root = Path(cwd_env).parent
    else:
        env_root = None

    user_env = CONFIG_DIR / ".env"
    if user_env.exists():
        load_dotenv(user_env, override=False)

    return env_root


def _strip_sqlite_scheme(raw: str) -> str:
    if raw.startswith("sqlite:////"):
        return "/" + raw.removeprefix("sqlite:////")
    if raw.startswith("sqlite:///"):
        return raw.removeprefix("sqlite:///")
    return raw


def resolve_db_path(explicit: str | Path | None = None) -> Path:
    """Resolve SQLite database path without silently creating a replacement on misconfiguration."""
    env_root = _load_env()

    if explicit is not None:
        raw = str(explicit)
        configured = True
    elif env_val := os.getenv("SEEOOTTER_DB_URL") or os.getenv("SEOOTTER_DB_PATH"):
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

    if configured and not path.exists() and explicit is None:
        raise FileNotFoundError(
            f"Configured database does not exist: {path}. "
            "Set SEEOOTTER_DB_URL to your database path; no empty replacement was created."
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def resolve_secrets_path(explicit: str | Path | None = None) -> Path:
    """Resolve Google OAuth client_secrets.json path."""
    _load_env()
    if explicit is not None:
        return Path(explicit).expanduser()
    if env_val := os.getenv("SEEOOTTER_CLIENT_SECRETS"):
        return Path(env_val).expanduser()
    return CONFIG_DIR / "client_secrets.json"


def resolve_token_path(explicit: str | Path | None = None) -> Path:
    """Resolve Google OAuth token cache path, checking cwd and ~/.config/seootter."""
    env_root = _load_env()
    if explicit is not None:
        return Path(explicit).expanduser()
    if env_val := os.getenv("SEEOOTTER_TOKEN_PATH"):
        return Path(env_val).expanduser()

    candidates = [
        CONFIG_DIR / "token.pickle",
        Path.cwd() / "token.pickle",
    ]
    if env_root:
        candidates.append(env_root / "token.pickle")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return CONFIG_DIR / "token.pickle"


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
    return explicit or os.getenv("PS_API_KEY") or os.getenv("PAGESPEED_API_KEY")


def resolve_service_account_path(explicit: str | Path | None = None) -> Path | None:
    """Resolve optional Google Service Account JSON key for headless/CI GSC access."""
    _load_env()
    if explicit is not None:
        return Path(explicit).expanduser()
    env_val = os.getenv("SEEOOTTER_SERVICE_ACCOUNT") or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if env_val:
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
    ) -> Settings:
        return cls(
            db_path=resolve_db_path(db_path),
            secrets_path=resolve_secrets_path(secrets_path),
            token_path=resolve_token_path(token_path),
            service_account_path=resolve_service_account_path(service_account_path),
            bing_api_key=resolve_bing_api_key(bing_api_key),
            indexnow_key=resolve_indexnow_key(indexnow_key),
            pagespeed_api_key=resolve_pagespeed_api_key(pagespeed_api_key),
        )
