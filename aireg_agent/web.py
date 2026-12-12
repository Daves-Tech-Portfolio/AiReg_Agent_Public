"""Native browser surface and short-lived tester sessions for Agent runs."""
from hashlib import sha256
from hmac import compare_digest, digest
import json
import os
from pathlib import Path
import re
from time import time
from secrets import token_hex
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.datastructures import MutableHeaders

from .company import browser_company_advance, company_enabled, public_company_enabled
from .expanded import expanded_enabled
from .public_access import BROWSER_SESSION_SECONDS, PublicIdentity, browser_expiry, public_context, trusted_network

PUBLIC = Path(__file__).with_name("web")
COOKIE = "aireg_agent_demo"
PUBLIC_COOKIE = "__Host-aireg_agent_public"
LIFETIME = BROWSER_SESSION_SECONDS
PROTECTED = re.compile(r"/api/runs(?:/.*)?|/api/freshness-investigations(?:/.*)?")
BROWSER_RUN = re.compile(
    r"/api/runs(?:/preview|/prepare|/[a-f0-9]{32}(?:/progress|/clarify|/cancel|/cancel-request)?)?"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; object-src 'none'; "
    "frame-ancestors 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


def demo_config():
    if any(os.getenv(flag) != "1" for flag in (
        "AIREG_AGENT_WEB_LIVE_ENABLED", "AIREG_AGENT_API_ENABLED", "AIREG_AGENT_ENABLE_INDEX",
        "AIREG_AGENT_ENABLE_SMARTROUTER",
    )) or not all(os.getenv(binding) for binding in (
        "AIREG_AGENT_INDEX_ORIGIN", "AIREG_AGENT_INDEX_SEARCH_TOKEN",
        "AIREG_AGENT_SMARTROUTER_API_KEY",
    )):
        return None
    secret = os.getenv("AIREG_AGENT_WEB_SESSION_SECRET", "")
    origin = os.getenv("AIREG_AGENT_WEB_ORIGIN", "")
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return None
    schemes = ("https",) if os.getenv("VERCEL") == "1" else ("http", "https")
    if (len(secret.encode()) < 32 or parsed.scheme not in schemes or not parsed.hostname or
            parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
        return None
    try:
        testers = json.loads(os.getenv("AIREG_AGENT_WEB_TESTERS", "{}"))
    except ValueError:
        return None
    if not isinstance(testers, dict) or not 1 <= len(testers) <= 100:
        return None
    raw_callers = os.getenv("AIREG_AGENT_AUTHORIZED_CALLERS", "")
    allowed = [part.strip() for part in raw_callers.split(",")]
    if len(allowed) > 100 or any(not re.fullmatch(r"[a-f0-9]{64}", row) for row in allowed):
        return None
    used = set()
    for name, entry in testers.items():
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", name) or not isinstance(entry, dict):
            return None
        pass_hash = entry.get("pass_sha256")
        caller = entry.get("caller_token")
        if not isinstance(pass_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", pass_hash):
            return None
        if not isinstance(caller, str) or not re.fullmatch(r"[!-~]{32,512}", caller):
            return None
        caller_hash = sha256(caller.encode()).hexdigest()
        if caller_hash not in allowed or pass_hash == caller_hash or pass_hash in used or caller_hash in used:
            return None
        used.update((pass_hash, caller_hash))
    return secret.encode(), origin, testers


def public_config():
    if os.getenv("AIREG_AGENT_WEB_PUBLIC_ENABLED") != "1" or any(os.getenv(flag) != "1" for flag in (
        "AIREG_AGENT_API_ENABLED", "AIREG_AGENT_ENABLE_INDEX", "AIREG_AGENT_ENABLE_SMARTROUTER",
    )) or not all(os.getenv(key) for key in (
        "AIREG_AGENT_INDEX_ORIGIN", "AIREG_AGENT_INDEX_SEARCH_TOKEN", "AIREG_AGENT_SMARTROUTER_API_KEY",
    )):
        return None
    secret = os.getenv("AIREG_AGENT_WEB_SESSION_SECRET", "")
    origin = os.getenv("AIREG_AGENT_WEB_ORIGIN", "")
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return None
    if (len(secret.encode()) < 32 or parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.path or parsed.query or parsed.fragment):
        return None
    return secret.encode(), origin


def anonymous_cookie(session, expires, secret):
    value = f"{session}.{expires}"
    return f"{value}.{digest(secret, ('public-browser.v1:' + value).encode(), 'sha256').hex()}"


def anonymous_session(request, config):
    if config is None:
        return None
    secret, _ = config
    value = request.cookies.get(PUBLIC_COOKIE, "")
    if not re.fullmatch(r"[a-f0-9]{64}\.[0-9]{1,12}\.[a-f0-9]{64}", value):
        return None
    session, expires, _ = value.split(".")
    if not 0 < int(expires) - time() <= LIFETIME or not compare_digest(anonymous_cookie(session, expires, secret), value):
        return None
    return session, int(expires)


def cookie_value(name, expires, secret):
    value = f"{name}.{expires}"
    return f"{value}.{digest(secret, value.encode(), 'sha256').hex()}"


def session_caller(request, config):
    if config is None:
        return None
    secret, _, testers = config
    token = request.cookies.get(COOKIE, "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}\.[0-9]{1,12}\.[a-f0-9]{64}", token):
        return None
    name, expiry, _ = token.split(".")
    if not 0 < int(expiry) - time() <= LIFETIME:
        return None
    if not compare_digest(cookie_value(name, expiry, secret), token):
        return None
    caller = testers.get(name, {}).get("caller_token")
    return (caller, int(expiry)) if caller else None


def no_store(status, body):
    return JSONResponse(body, status, headers={"Cache-Control": "private, no-store"})


def browser_capabilities(enabled, signed_in):
    return {"enabled": enabled, "signedIn": signed_in,
            **({"expandedCorpus": True, **({"companyAssessment": True} if company_enabled() else {})}
               if signed_in and expanded_enabled() else {})}


class BrowserRunAccess:
    """Translate approved browser sessions into the existing per-caller bearer identity."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not PROTECTED.fullmatch(scope["path"]):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        config = demo_config()
        production = os.getenv("VERCEL_ENV") == "production"
        browser_run = BROWSER_RUN.fullmatch(scope["path"])
        public = public_config()
        public_mode = os.getenv("AIREG_AGENT_WEB_PUBLIC_ENABLED") == "1"
        caller = session_caller(request, config) if not public_mode or company_enabled() else None
        company_advance = (company_enabled() and (not public_mode or caller or public_company_enabled()) and request.method == "POST"
                           and re.fullmatch(r"/api/runs/[a-f0-9]{32}/advance", scope["path"]) is not None)
        browser_run = browser_run or company_advance
        caller = caller if browser_run else None
        identity = None
        expires = None
        if public_mode and browser_run and not caller:
            if public is None:
                await no_store(503, {"detail": "Public browser research is unavailable."})(scope, receive, send)
                return
            if request.method != "GET" and request.headers.get("origin") != public[1]:
                await no_store(403, {"detail": "Origin not allowed."})(scope, receive, send)
                return
            try:
                network = trusted_network(request, public[0], os.environ)
            except ValueError:
                await no_store(503, {"detail": "Public network admission unavailable."})(scope, receive, send)
                return
            session = anonymous_session(request, public)
            if not session:
                await no_store(401, {"detail": "Refresh the public browser session."})(scope, receive, send)
                return
            session, expires = session
            owner = "public-" + digest(public[0], ("public-owner.v1:" + session).encode(), "sha256").hex()
            identity = PublicIdentity(owner, network)
        if identity is None:
            if caller:
                caller, expires = caller
                if request.method != "GET" and request.headers.get("origin") != config[1]:
                    await no_store(403, {"detail": "Origin not allowed."})(scope, receive, send)
                    return
                scope = {**scope, "headers": list(scope["headers"])}
                MutableHeaders(scope=scope)["authorization"] = f"Bearer {caller}"
            elif production:
                if config is None or not browser_run:
                    response = no_store(503, {"detail": "Live browser research is unavailable."})
                else:
                    response = no_store(401, {"detail": "A demo session is required."})
                await response(scope, receive, send)
                return

        async def send_private(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["cache-control"] = "private, no-store"
            await send(message)

        token = public_context.set(identity)
        expiry_token = browser_expiry.set(expires)
        advance_token = browser_company_advance.set(bool(company_advance and (caller or identity)))
        try:
            await self.app(scope, receive, send_private)
        finally:
            browser_company_advance.reset(advance_token)
            browser_expiry.reset(expiry_token)
            public_context.reset(token)


def install_web(app):
    app.add_middleware(BrowserRunAccess)

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(PUBLIC / "index.html", headers=SECURITY_HEADERS)

    @app.get("/how-it-works", include_in_schema=False)
    def system_guide():
        return RedirectResponse("https://airegragsystem.vercel.app/how-it-works", headers=SECURITY_HEADERS)

    @app.get("/assets/{filename}", include_in_schema=False)
    def asset(filename: str):
        if filename not in {"agent.css", "agent.js", "replays.json", "brief-pdf.js",
                            "pdfmake-0.3.16.min.js", "research-latin.ttf", "research-arabic.ttf",
                            "research-cjk-common.woff2", "research-cjk-han-a.woff2",
                            "research-cjk-han-b.woff2", "research-cjk-extended.woff2"}:
            return no_store(404, {"detail": "Asset not found."})
        return FileResponse(PUBLIC / filename, headers=SECURITY_HEADERS)

    @app.get("/api/demo-session", include_in_schema=False)
    def demo_session(request: Request):
        if os.getenv("AIREG_AGENT_WEB_PUBLIC_ENABLED") == "1":
            config = public_config()
            if config is None:
                return no_store(503, {"detail": "Public browser research is unavailable."})
            if request.headers.get("origin") not in (None, config[1]) or request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
                return no_store(403, {"detail": "Origin not allowed."})
            tester_config = demo_config() if company_enabled() else None
            if session_caller(request, tester_config):
                return no_store(200, browser_capabilities(True, True))
            try:
                trusted_network(request, config[0], os.environ)
            except ValueError:
                return no_store(503, {"detail": "Public network admission unavailable."})
            session = anonymous_session(request, config)
            response = no_store(200, {"enabled": True, "signedIn": True, "publicAccess": True,
                                      "expandedCorpus": expanded_enabled(),
                                      **({"companyAssessment": True} if public_company_enabled() and expanded_enabled() else {}),
                                      **({"testerAccess": True} if tester_config else {})})
            if session is None:
                session = token_hex(32)
                response.set_cookie(PUBLIC_COOKIE, anonymous_cookie(session, int(time()) + LIFETIME, config[0]),
                                    max_age=LIFETIME, secure=True, httponly=True, samesite="strict", path="/")
            return response
        config = demo_config()
        return no_store(200, browser_capabilities(config is not None, bool(session_caller(request, config))))

    @app.post("/api/demo-session", include_in_schema=False)
    async def sign_in(request: Request):
        config = demo_config()
        if config is None:
            return no_store(503, {"detail": "Live browser research is unavailable."})
        secret, origin, testers = config
        if request.headers.get("origin") != origin:
            return no_store(403, {"detail": "Origin not allowed."})
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return no_store(415, {"detail": "Send JSON."})
        received = bytearray()
        async for chunk in request.stream():
            if len(received) + len(chunk) > 1024:
                return no_store(400, {"detail": "Invalid demo pass."})
            received.extend(chunk)
        try:
            body = json.loads(received)
        except ValueError:
            return no_store(400, {"detail": "Invalid demo pass."})
        demo_pass = body.get("pass") if isinstance(body, dict) else None
        if not isinstance(demo_pass, str) or not re.fullmatch(r"[!-~]{32,256}", demo_pass):
            return no_store(401, {"detail": "Invalid demo pass."})
        presented = sha256(demo_pass.encode()).hexdigest()
        name = next((name for name, item in testers.items()
                     if compare_digest(item["pass_sha256"], presented)), None)
        if name is None:
            return no_store(401, {"detail": "Invalid demo pass."})
        result = no_store(200, browser_capabilities(True, True))
        result.set_cookie(COOKIE, cookie_value(name, int(time()) + LIFETIME, secret),
                          max_age=LIFETIME, secure=origin.startswith("https://"), httponly=True, samesite="strict")
        return result

    @app.delete("/api/demo-session", include_in_schema=False)
    def sign_out(request: Request):
        if os.getenv("AIREG_AGENT_WEB_PUBLIC_ENABLED") == "1":
            config = public_config()
            if config is None:
                return no_store(503, {"detail": "Public browser research is unavailable."})
            if request.headers.get("origin") != config[1]:
                return no_store(403, {"detail": "Origin not allowed."})
            tester_config = demo_config() if company_enabled() else None
            result = no_store(200, {"enabled": True, "signedIn": False, "publicAccess": True,
                                    **({"testerAccess": True} if tester_config else {})})
            result.delete_cookie(PUBLIC_COOKIE, secure=True, httponly=True, samesite="strict", path="/")
            if tester_config:
                result.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict", path="/")
            return result
        config = demo_config()
        if config is not None and request.headers.get("origin") != config[1]:
            return no_store(403, {"detail": "Origin not allowed."})
        result = no_store(200, {"enabled": config is not None, "signedIn": False})
        result.delete_cookie(COOKIE, httponly=True, samesite="strict")
        return result
