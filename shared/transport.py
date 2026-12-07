"""Explicit transport policy shared by collector tools and relay clients.

LAN is an operator opt-in, not an IP-range heuristic. Bearer requests never
follow redirects: a validated origin must remain the credential destination.
"""
from dataclasses import dataclass
import ipaddress
import re
from urllib.parse import SplitResult, unquote, urlsplit

_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")


def has_unsafe_char(value: str) -> bool:
    return any(c.isspace() or c == "\\" or ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)


def _valid_host(host: str) -> bool:
    if not host or len(host) > 253 or "%" in host:
        return False
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
            return True
        except ValueError:
            return False
    return all(_HOST_LABEL.fullmatch(label) for label in host.split("."))


@dataclass(frozen=True)
class TransportPolicy:
    allow_lan_http: bool = False

    def validate_endpoint(self, value: str, *, websocket: bool = False,
                          loopback_hosts=("localhost", "127.0.0.1", "::1")) -> SplitResult:
        """Validate before any parser normalizes away controls or credentials."""
        if (not isinstance(value, str) or not value or has_unsafe_char(value)
                or "?" in value or "#" in value or has_unsafe_char(unquote(value))):
            raise ValueError("Invalid relay endpoint: controls, whitespace, query and fragment are forbidden")
        try:
            url = urlsplit(value)
            port, host = url.port, url.hostname
        except ValueError:
            raise ValueError("Invalid relay endpoint host or port") from None
        schemes = ("ws", "wss") if websocket else ("http", "https")
        if (url.scheme not in schemes or not host or not _valid_host(host)
                or url.username is not None or url.password is not None or "@" in url.netloc
                or url.netloc.endswith(":") or (port is not None and not 1 <= port <= 65535)):
            raise ValueError("Invalid relay endpoint scheme, host, credentials or port")
        if url.scheme in ("http", "ws") and not self.allow_lan_http and host not in loopback_hosts:
            raise ValueError("Plain HTTP/WS requires explicit --allow-lan-http outside loopback")
        return url

    def validate_origin(self, value: str, *, allow_events_path: bool = False,
                        loopback_hosts=("localhost", "127.0.0.1", "::1")) -> str:
        url = self.validate_endpoint(value, loopback_hosts=loopback_hosts)
        paths = ("", "/", "/api/v1/events") if allow_events_path else ("", "/")
        if url.path not in paths:
            raise ValueError("Invalid relay URL: path must be empty or root '/'")
        host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
        default = 443 if url.scheme == "https" else 80
        port = f":{url.port}" if url.port is not None and url.port != default else ""
        return f"{url.scheme}://{host}{port}"

    @staticmethod
    def reject_redirect(status: int) -> None:
        if 300 <= status < 400:
            raise ValueError("Relay redirects are forbidden; configure the final endpoint explicitly")


SERVER_POLICY = TransportPolicy()
LAN_POLICY = TransportPolicy(allow_lan_http=True)
