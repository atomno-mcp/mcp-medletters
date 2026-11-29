"""Configuration for the local MCP process."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import SecretStr

PREFIX = "MCP_MEDLETTERS"
DEFAULT_API_BASE = "https://cabinet.atomno-api.ru"
DATA_API_BASE = "https://cabinet.atomno-data.ru"
DEFAULT_TIMEOUT = 30.0


def _api_base(value: str) -> str:
    origin = value.rstrip("/")
    if origin in (DEFAULT_API_BASE, DATA_API_BASE):
        return origin

    try:
        url = urlsplit(origin)
        port = url.port
    except ValueError:
        port = None
    else:
        if (
            url.scheme in ("http", "https")
            and url.hostname in ("127.0.0.1", "::1")
            and port
            and not url.path
            and not url.query
            and not url.fragment
            and origin in (f"{url.scheme}://127.0.0.1:{port}", f"{url.scheme}://[::1]:{port}")
        ):
            return origin
    raise ValueError(f"{PREFIX}_BASE_URL must be an Atomno API origin or a loopback test origin")


@dataclass(frozen=True)
class Settings:
    base_url: str
    api_key: SecretStr | None
    timeout: float

    @classmethod
    def from_env(cls) -> Settings:
        base_url = _api_base(os.environ.get(f"{PREFIX}_BASE_URL", DEFAULT_API_BASE))
        key = os.environ.get(f"{PREFIX}_API_KEY")
        if key and (not key.isascii() or not all(33 <= ord(character) <= 126 for character in key)):
            raise ValueError(f"{PREFIX}_API_KEY contains invalid characters")
        try:
            timeout = float(os.environ.get(f"{PREFIX}_TIMEOUT", str(DEFAULT_TIMEOUT)))
        except ValueError:
            timeout = math.nan
        if not 0 < timeout <= 120:
            raise ValueError(f"{PREFIX}_TIMEOUT must be a number greater than 0 and at most 120")
        return cls(base_url, SecretStr(key) if key else None, timeout)
