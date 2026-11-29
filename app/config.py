from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    db_path: Path = Path("/srv/proteinmind/data/proteinmind.db")
    static_dir: Path = Path("/srv/proteinmind/static")
    access_code_hash: str = ""
    access_code_salt: str = ""
    admin_token: str = ""
    bridge_url: str = "http://127.0.0.1:9101"
    bridge_token: str = ""
    ip_hash_salt: str = ""
    allowed_origins: tuple[str, ...] = ()
    serve_static: bool = False
    chat_auth_mode: str = "neon"

    @classmethod
    def from_env(cls) -> "Settings":
        origins = tuple(
            item.strip()
            for item in os.getenv("ALLOWED_ORIGINS", "").split(",")
            if item.strip()
        )
        return cls(
            db_path=Path(os.getenv("DB_PATH", "/srv/proteinmind/data/proteinmind.db")),
            static_dir=Path(os.getenv("STATIC_DIR", "/srv/proteinmind/static")),
            access_code_hash=os.getenv("CHAT_ACCESS_CODE_HASH", ""),
            access_code_salt=os.getenv("CHAT_ACCESS_CODE_SALT", ""),
            admin_token=os.getenv("ADMIN_TOKEN", ""),
            bridge_url=os.getenv("BRIDGE_URL", "http://127.0.0.1:9101"),
            bridge_token=os.getenv("BRIDGE_TOKEN", ""),
            ip_hash_salt=os.getenv("IP_HASH_SALT", ""),
            allowed_origins=origins,
            serve_static=_env_bool(os.getenv("SERVE_STATIC"), False),
            chat_auth_mode=os.getenv("CHAT_AUTH_MODE", "neon").strip().lower(),
        )
