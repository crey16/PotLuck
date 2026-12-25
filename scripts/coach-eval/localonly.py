"""Loopback-only guards for the coach eval (#61).

Every URL or DSN the eval touches (local Supabase API, local Postgres, the
API on 8011, the engine on 8090) must point at 127.0.0.1, localhost or ::1.
The rules mirror ``scripts/localdb/guard.sh``: every host of a libpq
multi-host DSN and every ``host=``/``hostaddr=`` parameter counts, and
shapes that parsers disagree on (a backslash, two ``@``) are refused.

Values are read from ``.env.localdev`` and ``~/.potluck-localdb/users.env``
only. ``.env.local`` points at production and is never opened: any attempt
to read a file of that name raises before ``open``. Error messages carry the
variable name, never the value.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
FORBIDDEN_FILES = frozenset({".env.local"})
USERS_ENV = Path.home() / ".potluck-localdb" / "users.env"
TARGET_KEYS = ("SUPABASE_URL", "NEXT_PUBLIC_SUPABASE_URL", "DATABASE_URL", "DIRECT_URL", "API_URL")


class LocalOnlyError(RuntimeError):
    """A target is not loopback, or a forbidden file was about to be read."""


def _hosts(url: str) -> list[str] | None:
    """Every host ``url`` could connect to, lowercased; ``None`` if invalid."""
    value = url.strip().lower()
    if "://" not in value:
        return None
    rest = value.split("://", 1)[1]
    cut = len(rest)
    for sep in "/?#":
        index = rest.find(sep)
        if index != -1:
            cut = min(cut, index)
    authority = rest[:cut]
    if "\\" in authority or authority.count("@") > 1:
        return None
    hostport = authority.rsplit("@", 1)[-1]
    hosts: list[str] = []
    for item in hostport.split(","):
        if item.startswith("["):
            host = item[1:].split("]", 1)[0]
        else:
            host = item.split(":", 1)[0]
        if not host:
            return None
        hosts.append(host)
    if "?" in rest:
        query = rest.split("?", 1)[1].split("#", 1)[0]
        for key, val in parse_qsl(query, keep_blank_values=True):
            if key in ("host", "hostaddr"):
                for host in val.split(","):
                    host = host.strip("[]")
                    if not host:
                        return None
                    hosts.append(host)
    return hosts


def is_loopback_url(url: str) -> bool:
    hosts = _hosts(url or "")
    return bool(hosts) and all(host in LOOPBACK for host in hosts)


def require_loopback(label: str, url: str) -> str:
    """Return ``url`` if every host is loopback, else raise (naming ``label``)."""
    if not is_loopback_url(url):
        raise LocalOnlyError(
            f"{label} is not a loopback address (allowed hosts: 127.0.0.1, localhost, ::1)"
        )
    return url


def read_env_file(path: Path | str) -> dict[str, str]:
    """Parse ``NAME=value`` lines (optional ``export``, quotes stripped)."""
    path = Path(path)
    if path.name in FORBIDDEN_FILES:
        raise LocalOnlyError(f"refusing to read {path.name}: it points at production")
    values: dict[str, str] = {}
    with open(path, encoding="utf8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            name, value = line.split("=", 1)
            name = name.strip()
            if not name.replace("_", "a").isalnum():
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[name] = value
    return values


def load_localdev(app_root: Path | str) -> dict[str, str]:
    """``.env.localdev`` from ``app_root``, with every target key guarded."""
    path = Path(app_root) / ".env.localdev"
    if not path.is_file():
        raise LocalOnlyError(".env.localdev does not exist - run `npm run localdb:up` first")
    env = read_env_file(path)
    for key, value in env.items():
        if key in TARGET_KEYS or key.endswith("_URL"):
            if key == "NEXT_PUBLIC_SITE_URL" and not value:
                continue
            require_loopback(f"{key} in .env.localdev", value)
    if "DATABASE_URL" not in env or "SUPABASE_URL" not in env:
        raise LocalOnlyError(".env.localdev must define SUPABASE_URL and DATABASE_URL")
    return env


@dataclass(frozen=True)
class Credentials:
    email: str = field(repr=False)
    password: str = field(repr=False)

    def __repr__(self) -> str:
        return "Credentials(<hidden>)"


def load_player(path: Path | str = USERS_ENV, number: int = 2) -> Credentials:
    """The local test user ``number`` from ``users.env`` (never printed)."""
    env = read_env_file(path)
    try:
        return Credentials(
            env[f"LOCALDB_PLAYER{number}_EMAIL"], env[f"LOCALDB_PLAYER{number}_PASSWORD"]
        )
    except KeyError:
        raise LocalOnlyError(f"users.env has no LOCALDB_PLAYER{number} credentials") from None


def app_root() -> Path:
    """The checkout this script lives in (``scripts/coach-eval/..``)."""
    return Path(__file__).resolve().parents[2]


def env_or(key: str, default: str) -> str:
    return os.environ.get(key) or default
