"""Read a user-selected public page and retain only attributable product facts."""

from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
from ipaddress import ip_address, ip_network
import re
import socket
import ssl
from time import monotonic
from urllib.parse import urljoin, urlsplit

MAX_PAGE_BYTES = 256_000
MAX_TEXT_CHARS = 6_000
PUBLIC_IPV6 = ip_network("2000::/3")
FACT_FIELDS = ("activity", "users", "decision", "data")
PUBLIC_HTTPS_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}", re.I)


def product_url(value):
    """Limit input to a public HTTPS URL with no credentials or query parameters."""
    if not isinstance(value, str) or not 1 <= len(value) <= 1000 or not value.isascii():
        raise ValueError("Use a public HTTPS product page.")
    if re.search(r"[\s\\\x00-\x1f\x7f]", value):
        raise ValueError("Use a public HTTPS product page.")
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or not PUBLIC_HTTPS_HOST.fullmatch(url.hostname)
            or url.netloc.lower() not in {url.hostname, f"{url.hostname}:443"}
            or url.query or url.fragment or url.hostname.endswith((".local", ".localhost", ".internal"))):
        raise ValueError("Use a public HTTPS product page without sign-in links or query parameters.")
    return url


def public_addresses(host):
    addresses = list(dict.fromkeys(
        row[4][0] for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ))
    # Reject mixed DNS answers and transition addresses. The HTTP client
    # connects to an already checked address without resolving the name again.
    for address in addresses:
        value = ip_address(address)
        if (not value.is_global or value.is_multicast or value.is_reserved
                or (value.version == 6 and value not in PUBLIC_IPV6)
                or getattr(value, "sixtofour", None) or getattr(value, "teredo", None)):
            raise ValueError("The destination is outside public page access.")
    if not addresses:
        raise ValueError("The destination could not be resolved.")
    return sorted(addresses, key=lambda address: ip_address(address).version)


class DeadlineSocket(ssl.SSLSocket):
    def read(self, len=1024, buffer=None):
        if (deadline := getattr(self, "response_deadline", None)) is not None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            self.settimeout(min(3, remaining))
        return super().read(len, buffer)


class PublicPageConnection(HTTPSConnection):
    def __init__(self, hostname, address, timeout, deadline):
        context = ssl.create_default_context()
        context.sslsocket_class = DeadlineSocket
        super().__init__(hostname, 443, timeout=timeout, context=context)
        self.address = address
        self.deadline = deadline

    def connect(self):
        sock = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
            self.sock.response_deadline = self.deadline
        except BaseException:
            sock.close()
            raise


class PageText(HTMLParser):
    excluded = {"script", "style", "template", "noscript", "svg", "iframe", "head", "nav", "footer"}
    void = {"br", "img", "input", "link", "meta", "source", "hr", "area", "base", "col", "embed", "param", "track", "wbr"}

    def __init__(self):
        super().__init__()
        self.hidden = []
        self.pieces = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag not in self.void and (self.hidden or tag in self.excluded or "hidden" in attrs
                                    or attrs.get("aria-hidden") == "true"
                                    or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden",
                                                 attrs.get("style") or "", re.I)):
            self.hidden.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag not in self.void:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in self.hidden:
            index = len(self.hidden) - 1 - self.hidden[::-1].index(tag)
            del self.hidden[index:]

    def handle_data(self, data):
        if not self.hidden and (text := " ".join(data.split())):
            self.pieces.append(text)


def read_product_page(value, *, deadline=None):
    value, body = read_public_resource(value, deadline=deadline)
    parser = PageText()
    parser.feed(body)
    parser.close()
    return value, " ".join(parser.pieces)[:MAX_TEXT_CHARS]


class PublicPageStatus(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__("Public page is unavailable.")


def read_public_resource(value, *, deadline=None, hosts=None, media_type="text/html", allowed=None):
    deadline = min(deadline if deadline is not None else float("inf"), monotonic() + 8)
    for _ in range(3):
        url = product_url(value)
        if (hosts is not None and url.hostname not in hosts) or (allowed is not None and not allowed(value)):
            raise ValueError("Page is outside the approved website scope.")
        addresses = public_addresses(url.hostname)
        for i, address in enumerate(addresses[:2]):
            timeout = min(3, deadline - monotonic())
            if timeout <= 0:
                raise TimeoutError
            connection = PublicPageConnection(url.hostname, address, timeout, deadline)
            try:
                connection.connect()
            except (ConnectionError, TimeoutError):
                connection.close()
                if i + 1 >= min(len(addresses), 2):
                    raise
            else:
                break
        try:
            connection.request("GET", url.path or "/", headers={"Accept": media_type, "Accept-Encoding": "identity"})
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                value = urljoin(value, response.getheader("Location"))
                continue
            if response.status != 200:
                raise PublicPageStatus(response.status)
            if (response.headers.get_content_type() != media_type
                    or response.getheader("Content-Encoding", "identity").lower() != "identity"):
                raise ValueError("Product page is unavailable.")
            body = bytearray()
            while True:
                if monotonic() >= deadline:
                    raise TimeoutError
                part = response.read1(8192)
                if not part:
                    break
                body.extend(part)
                if len(body) > MAX_PAGE_BYTES:
                    raise ValueError("Product page exceeds the size limit.")
        finally:
            connection.close()
        return value, body.decode("utf-8", errors="replace")
    raise ValueError("Product page redirected too many times.")


def candidate_facts(text, result, valid_text):
    if not isinstance(result, dict) or set(result) != {"facts"}:
        return []
    facts = result["facts"]
    if not isinstance(facts, dict) or not facts.keys() <= set(FACT_FIELDS):
        return []
    return [{"field": field, "text": claim} for field in FACT_FIELDS
            if isinstance(claim := facts.get(field), str) and 12 <= len(claim) <= 240
            and claim in text and valid_text(claim, 240)]


def inspect_product(url, extract, *, deadline=None):
    from .navigation import public_prose, redact_reported_text

    try:
        effective_url, text = read_product_page(url, deadline=deadline)
    except (ValueError, OSError, HTTPException):
        return {"status": "unavailable"}
    text = redact_reported_text(text)
    facts = candidate_facts(text, extract(text), public_prose) if text else []
    return {"status": "review" if facts else "unavailable", "url": effective_url,
            "readOn": datetime.now(timezone.utc).date().isoformat(), "facts": facts}


def product_selection(context, answer):
    from .navigation import public_prose

    if not isinstance(answer, dict) or set(answer) != {"decision", "description"}:
        raise ValueError("Review the product details or continue without them.")
    decision, description = answer["decision"], answer["description"]
    if decision == "describe" and public_prose(description, 240):
        return {"status": "confirmed", "facts": [{"field": "activity", "text": description.strip()}]}
    if decision == "confirm" and description is None and context["status"] == "review":
        return {**context, "status": "confirmed"}
    if decision == "skip" and description is None:
        return {"status": "unavailable" if context["status"] == "unavailable" else "skipped"}
    raise ValueError("Review the product details or continue without them.")
