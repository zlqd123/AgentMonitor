"""Read-only pairing deep-link generator, validator, and terminal QR renderer."""
from __future__ import annotations

import argparse
import ipaddress
from pathlib import Path
import re
import sys
from urllib.parse import quote, unquote, urlsplit

from collector.redactor import sanitize_display_text
from collector.platform_support import read_private_bytes
from shared.transport import TransportPolicy
from desktop_runtime.qr import (
    MAX_QR_BYTES, MAX_QR_VERSION, _MASK_PREDICATES, _QR_SPECS, _bch, _gf_mul,
    encode_qr_matrix, render_qr_ascii,
)

PAIRING_SCHEME = "agentmonitor"
PAIRING_HOST = "pair"
PAIRING_VERSION = "1"
COLLECTOR_TOKEN_PREFIX = "amc_"
VIEWER_TOKEN_PREFIX = "amv_"
MIN_TOKEN_LEN = 8
MAX_TOKEN_LEN = 256
MAX_LABEL_LEN = 40
_MAX_SECRET_FILE_BYTES = 1024
_DEFAULT_STATE_DIR = Path("Library/Application Support/AgentMonitor-P0")
_PERCENT_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_HOST_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def _validate_host(host: str) -> bool:
    """Retain the host validator used by desktop V2 pairing."""
    if not host or len(host) > 253 or host.startswith(".") or host.endswith("."):
        return False
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
            return True
        except ValueError:
            return False
    return all(_HOST_LABEL.fullmatch(part) for part in host.split("."))


def _has_unsafe_uri_char(value: str) -> bool:
    return any(
        ch.isspace() or ch == "\\" or ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F
        for ch in value
    )


def _validate_relay_url(relay_url: str, *, allow_events_path: bool = False,
                        allow_lan_http: bool = False) -> str:
    # Preserve the original server pairing loopback rule (127.0.0.1 only).
    return TransportPolicy(allow_lan_http).validate_origin(
        relay_url, allow_events_path=allow_events_path, loopback_hosts=("127.0.0.1",),
    )


def _validate_scheme(scheme: str) -> str:
    if scheme not in (PAIRING_SCHEME, "agentmonitorlan"):
        raise ValueError("Pairing scheme must be agentmonitor or agentmonitorlan")
    return scheme


def _validate_viewer_token(viewer_token: str) -> str:
    if not isinstance(viewer_token, str):
        raise ValueError("Viewer token must be a string")
    if not (MIN_TOKEN_LEN <= len(viewer_token) <= MAX_TOKEN_LEN):
        raise ValueError(f"Viewer token length must be between {MIN_TOKEN_LEN} and {MAX_TOKEN_LEN}")
    if any(not (33 <= ord(ch) <= 126) for ch in viewer_token):
        raise ValueError("Viewer token must contain only visible ASCII characters (33..126)")
    if viewer_token.lower().startswith((COLLECTOR_TOKEN_PREFIX, "amc1-")):
        raise ValueError(
            "Collector write tokens (amc_*) cannot be used in read-only pairing URIs; "
            "provide a read-only viewer token (recommended prefix: amv_*)"
        )
    return viewer_token


def mask_token(token: str) -> str:
    """Return a non-sensitive diagnostic representation of a token."""
    return f"**** (len={len(token)})" if len(token) <= 8 else f"{token[:2]}****{token[-2:]} (len={len(token)})"


def build_pairing_uri(relay_url: str, viewer_token: str, *, label: str | None = None,
                      scheme: str = PAIRING_SCHEME, allow_lan_http: bool = False) -> str:
    """Build a read-only deep link; LAN transport and scheme are explicit options."""
    scheme = _validate_scheme(scheme)
    normalized_url = _validate_relay_url(relay_url, allow_lan_http=allow_lan_http)
    token = _validate_viewer_token(viewer_token)
    if label is not None and not isinstance(label, str):
        raise ValueError("Label must be a string or None")
    clean_label = sanitize_display_text(label, max_len=MAX_LABEL_LEN) if label is not None else None
    params = [f"v={PAIRING_VERSION}", f"url={quote(normalized_url, safe='')}", f"token={quote(token, safe='')}"]
    if clean_label:
        params.append(f"label={quote(clean_label, safe='')}")
    return f"{scheme}://{PAIRING_HOST}?" + "&".join(params)


def _pairing_parameters(uri: str, *, scheme: str = PAIRING_SCHEME) -> dict[str, str]:
    scheme = _validate_scheme(scheme)
    if not isinstance(uri, str) or not uri or _has_unsafe_uri_char(uri):
        raise ValueError("Invalid pairing URI")
    parsed = urlsplit(uri)
    if parsed.scheme.lower() != scheme or parsed.netloc.lower() != PAIRING_HOST:
        raise ValueError(f"Pairing URI must start with {scheme}://pair")
    if parsed.username is not None or parsed.password is not None or parsed.path not in ("", "/"):
        raise ValueError("Invalid pairing URI authority or path")
    if "#" in uri or not parsed.query:
        raise ValueError("Pairing URI must include query parameters and no fragment")

    params: dict[str, str] = {}
    for item in parsed.query.split("&"):
        if "=" not in item:
            raise ValueError("Malformed query item in pairing URI")
        raw_key, raw_val = item.split("=", 1)
        if _PERCENT_ESCAPE.search(raw_key) or _PERCENT_ESCAPE.search(raw_val):
            raise ValueError("Invalid percent-encoding in pairing URI")
        try:
            key = unquote(raw_key, errors="strict")
            decoded_val = unquote(raw_val, errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError("Invalid UTF-8 percent-encoding in pairing URI") from exc
        if key in params:
            raise ValueError(f"Duplicate pairing URI parameter: {key}")
        params[key] = decoded_val

    return params


def _parse_remote_parameters(params, *, allow_lan_http=False):
    if params.keys() - {"v", "url", "token", "label"}:
        raise ValueError("Unsupported pairing URI parameter")
    if params.get("v") != PAIRING_VERSION:
        raise ValueError("Unsupported pairing URI version; expected v=1")
    if "url" not in params or "token" not in params:
        raise ValueError("Pairing URI requires both url and token parameters")
    relay_url = _validate_relay_url(params["url"], allow_lan_http=allow_lan_http)
    viewer_token = _validate_viewer_token(params["token"])
    raw_label = params.get("label")
    if raw_label is not None and any(
        ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F
        or ch in ("\u2028", "\u2029") or 0xD800 <= ord(ch) <= 0xDFFF
        for ch in raw_label
    ):
        raise ValueError("Invalid control characters in pairing label")
    clean_label = sanitize_display_text(raw_label, max_len=MAX_LABEL_LEN) if raw_label else None
    return {"version": 1, "relay_url": relay_url, "viewer_token": viewer_token, "label": clean_label}


def parse_pairing_uri(uri: str, *, scheme: str = PAIRING_SCHEME,
                      allow_lan_http: bool = False) -> dict[str, object]:
    """Parse a V1 URI with an explicitly selected scheme and transport policy."""
    return _parse_remote_parameters(
        _pairing_parameters(uri, scheme=scheme), allow_lan_http=allow_lan_http,
    )


def parse_pairing_uri_any(uri: str, *, now=None, scheme: str = PAIRING_SCHEME,
                          allow_lan_http: bool = False) -> dict[str, object]:
    params = _pairing_parameters(uri, scheme=scheme)
    if params.get("v") == "2":
        from desktop_runtime.pairing_uri import parse_lan_parameters
        if scheme != PAIRING_SCHEME:
            raise ValueError("V2 LAN pairing requires agentmonitor://pair")
        return parse_lan_parameters(params, now=now)
    return _parse_remote_parameters(params, allow_lan_http=allow_lan_http)


def build_lan_pairing_uri(device_id, name, host, port, fp, secret, exp, *, now=None) -> str:
    from desktop_runtime.pairing_uri import build_uri
    return build_uri(device_id, name, host, port, fp, secret, exp, now=now)


def _read_private_file(path: Path, *, label: str) -> str:
    raw = read_private_bytes(path, max_bytes=_MAX_SECRET_FILE_BYTES, label=label)
    try:
        lines = [line.strip() for line in raw.decode("utf-8").splitlines() if line.strip()]
    except UnicodeDecodeError as exc:
        raise ValueError(f"Invalid UTF-8 in {label}") from exc
    if len(lines) != 1:
        raise ValueError(f"Expected a single non-empty line in {label}")
    return lines[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m collector.pairing",
        description="Generate a read-only Agent Monitor pairing QR code without exposing tokens in argv.",
    )
    parser.add_argument("--endpoint", help="Relay HTTP or HTTPS origin URL")
    parser.add_argument("--endpoint-file", type=Path, default=None, help="Private owner-only relay-endpoint file")
    parser.add_argument("--token-file", type=Path, required=True, help="Private owner-only read-only viewer token file")
    parser.add_argument("--scheme", choices=(PAIRING_SCHEME, "agentmonitorlan"), default=PAIRING_SCHEME)
    parser.add_argument("--allow-lan-http", action="store_true", help="Explicitly allow non-loopback HTTP for a trusted LAN")
    parser.add_argument("--label", default=None, help="Optional display label (max 40 sanitized chars)")
    parser.add_argument("--no-qr", action="store_true", help="Print masked diagnostics only without QR code")
    parser.add_argument("--light-bg", action="store_true", help="Render non-inverted QR blocks for light terminals")
    args = parser.parse_args(argv)
    try:
        if args.endpoint is not None:
            relay_url = _validate_relay_url(args.endpoint, allow_lan_http=args.allow_lan_http)
        else:
            endpoint_file = args.endpoint_file or (Path.home() / _DEFAULT_STATE_DIR / "relay-endpoint")
            relay_url = _validate_relay_url(
                _read_private_file(endpoint_file, label="relay-endpoint file"), allow_events_path=True,
                allow_lan_http=args.allow_lan_http,
            )
        viewer_token = _validate_viewer_token(_read_private_file(args.token_file, label="viewer token file"))
        options = dict(scheme=args.scheme, allow_lan_http=args.allow_lan_http)
        uri = build_pairing_uri(relay_url, viewer_token, label=args.label, **options)
        parsed = parse_pairing_uri(uri, **options)
        print("Agent Monitor 只读配对诊断 (--no-qr)" if args.no_qr else "Agent Monitor 只读配对二维码")
        print(f"  Relay: {parsed['relay_url']}\n  Token: {mask_token(viewer_token)}")
        if parsed["label"]:
            print(f"  Label: {parsed['label']}")
        if args.no_qr:
            print(f"  URI 长度: {len(uri.encode('utf-8'))} 字节 (QR 上限 {MAX_QR_BYTES} 字节)")
            return 0
        print(f"\n{render_qr_ascii(uri, invert=not args.light_bg)}\n")
        print("使用说明：用手机系统相机 / 扫一扫扫描上方二维码，在 Agent Monitor 设置页核对域名后点「保存并开启监控」。")
        return 0
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
