"""Server-only browser identity. No HTTP header can populate this context."""
from contextvars import ContextVar
from dataclasses import dataclass
from hmac import digest
from ipaddress import ip_address, ip_network


BROWSER_SESSION_SECONDS = 3600
browser_expiry = ContextVar("agent_browser_expiry", default=None)


@dataclass(frozen=True)
class PublicIdentity:
    owner_token: str
    network_digest: str


public_context = ContextVar("agent_public_browser_identity", default=None)


def trusted_network(request, secret, env):
    if env.get("VERCEL") == "1" or env.get("VERCEL_ENV") in ("production", "preview"):
        if env.get("VERCEL") != "1":
            raise ValueError("Trusted public network unavailable.")
        address = request.headers.get("x-vercel-forwarded-for", "")
    else:
        # Local development uses the socket peer, never a forwarded header.
        address = request.client.host if request.client else ""
    try:
        ip = ip_address(address)
    except ValueError:
        raise ValueError("Trusted public network unavailable.") from None
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    network = ip_network(f"{ip}/{24 if ip.version == 4 else 64}", strict=False)
    return digest(secret, f"public-network.v1:{network}".encode(), "sha256").hex()
