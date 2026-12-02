"""Read opt-in login settings from a single local dotenv source."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from dotenv import dotenv_values


@dataclass(frozen=True)
class LoginSettings:
    status: str
    account: str = field(default="", repr=False)
    password: str = field(default="", repr=False)

    @property
    def enabled(self) -> bool:
        return self.status == "enabled" and bool(self.account.strip() and self.password.strip())


def load_login(path: Path | None = None, *, stream: TextIO | None = None) -> LoginSettings:
    if (path is None) == (stream is None):
        raise ValueError("Provide precisely one local dotenv source")
    try:
        if path is not None:
            try:
                with path.open(encoding="utf-8-sig") as local_file:
                    return load_login(stream=local_file)
            except FileNotFoundError:
                return LoginSettings("missing")
        values = dotenv_values(stream=stream, interpolate=False)
    except (OSError, UnicodeError):
        return LoginSettings("unreadable")
    switch = (values.get("AUTO_LOGIN_ENABLED") or "").strip().lower()
    if switch != "true":
        return LoginSettings("disabled" if switch in ("", "false") else "invalid_switch")
    account = values.get("PETITPLANET_ACCOUNT") or ""
    password = values.get("PETITPLANET_PASSWORD") or ""
    if not account.strip() or not password.strip():
        return LoginSettings("incomplete")
    return LoginSettings("enabled", account, password)
