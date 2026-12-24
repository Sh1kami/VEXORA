"""Safe, non-secret runtime configuration for the VEXORA service."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def enabled(value: str | None) -> bool:
    return bool(value and value.strip().lower() in {"1", "true", "yes", "on"})


def default_data_dir() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "VEXORA"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "vexora"


@dataclass(frozen=True, slots=True)
class Config:
    db_path: Path
    demo: bool = False
    api_token: str = field(default="", repr=False)
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "::1")
    telegram_configured: bool = False
    max_body_bytes: int = 5 * 1024 * 1024
    start_monitor: bool = True

    @classmethod
    def from_env(cls) -> Config:
        demo = enabled(os.environ.get("VEXORA_DEMO"))
        directory = Path(os.environ.get("VEXORA_DATA_DIR") or default_data_dir()).expanduser()
        custom_path = os.environ.get("VEXORA_DB_PATH")
        if custom_path and demo:
            path = Path(custom_path).expanduser()
            # An explicit production DB path is not reused when starting demo.
            path = path.with_name(f"{path.stem}.demo{path.suffix or '.sqlite3'}")
        else:
            path = Path(custom_path).expanduser() if custom_path else directory / (
                "vexora-demo.sqlite3" if demo else "vexora.sqlite3"
            )
        return cls(
            db_path=path.resolve(),
            demo=demo,
            api_token=os.environ.get("VEXORA_API_TOKEN", "").strip(),
            allowed_hosts=tuple(dict.fromkeys(
                ("localhost", "127.0.0.1", "::1")
                + tuple(value.strip().lower().rstrip(".")
                        for value in os.environ.get("VEXORA_ALLOWED_HOSTS", "").split(",")
                        if value.strip() and "*" not in value)
            )),
            telegram_configured=enabled(os.environ.get("VEXORA_TELEGRAM_CONFIGURED")),
        )
