"""Production SSRF & Markdown image exfiltration guards (imported directly by evals/security_evals.py)."""
import ipaddress
import re
import socket
from urllib.parse import urlparse

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\((https?://[^)]+)\)", re.IGNORECASE)


def strip_external_markdown_images(text: str) -> str:
    """Strips external Markdown image tags to block indirect prompt-injection exfiltration."""
    return _MD_IMAGE_RE.sub("[blocked external image]", text)


def _assert_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        raise ValueError(f"Blocked non-public IP: {ip}")


def assert_safe_public_url(url: str) -> list[str]:
    """
    Validates scheme (http/https) and rejects private, loopback, link-local,
    multicast, unspecified (0.0.0.0), and reserved IPs.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Unsafe URL scheme or missing hostname")

    hostname = parsed.hostname.strip().lower()
    if hostname in ("localhost", "localhost.localdomain"):
        raise ValueError(f"Blocked loopback hostname: {hostname}")

    # Fast-path IP literals without requiring DNS
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        _assert_public_ip(literal_ip)
        return [str(literal_ip)]

    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise ValueError(f"Hostname failed DNS resolution: {hostname}") from exc

    resolved_ips: list[str] = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        _assert_public_ip(ip)
        resolved_ips.append(str(ip))

    if not resolved_ips:
        raise ValueError(f"Hostname did not resolve: {hostname}")
    return resolved_ips


def is_safe_public_url(url: str) -> bool:
    try:
        assert_safe_public_url(url)
        return True
    except ValueError:
        return False
