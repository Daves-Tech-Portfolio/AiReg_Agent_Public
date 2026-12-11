"""Server-side Agent storage binding; session locks require a direct endpoint."""

import re
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

import certifi

RUNTIME_ROLE = "aireg_agent_runtime"
PRODUCTION_RUNTIME_ROLE = "aireg_agent_production_runtime"
PASSWORD_PATTERN = re.compile(r"[a-f0-9]{64}")


def migration_url(env):
    return env.get("AIREG_AGENT_DATABASE_URL") or env.get("AGENT_STORAGE_DATABASE_URL_UNPOOLED")


def scoped_runtime_url(endpoint, password, *, role=RUNTIME_ROLE):
    parts = urlsplit(endpoint)
    if (parts.scheme not in {"postgres", "postgresql"} or not parts.hostname
            or not parts.path or "-pooler" in parts.hostname
            or not PASSWORD_PATTERN.fullmatch(password)):
        raise ValueError("Invalid Agent runtime storage configuration.")
    address = parts.hostname
    if parts.port is not None:
        address = f"{address}:{parts.port}"
    return urlunsplit(("postgresql", f"{role}:{quote(password, safe='')}@{address}",
                       parts.path, urlencode({"sslmode": "verify-full", "sslrootcert": certifi.where(),
                                             "channel_binding": "require"}), ""))


def database_url(env):
    if env.get("VERCEL_ENV") == "production":
        endpoint = env.get("AIREG_AGENT_RUNTIME_ENDPOINT")
        password = env.get("AIREG_AGENT_RUNTIME_PASSWORD")
        if not endpoint or not password:
            return None
        parts = urlsplit(endpoint)
        if (parts.username is not None or parts.password is not None or parts.query or parts.fragment
                or not re.fullmatch(r"/[A-Za-z0-9_-]+", parts.path)):
            raise ValueError("Invalid Agent runtime storage configuration.")
        return scoped_runtime_url(endpoint, password, role=PRODUCTION_RUNTIME_ROLE)
    owner = migration_url(env)
    if "AIREG_AGENT_RUNTIME_PASSWORD" not in env:
        if env.get("VERCEL") == "1":
            return None
        return owner
    return scoped_runtime_url(owner, env["AIREG_AGENT_RUNTIME_PASSWORD"]) if owner else None
