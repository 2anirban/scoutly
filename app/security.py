"""Production SSRF & Markdown/HTML image exfiltration guards (imported by evals/security_evals.py)."""
import ipaddress
import re
import socket
from urllib.parse import urlparse

# Blocks standard Markdown images, protocol-relative URLs (//evil.com), angle-bracket URLs (<https://...>), and whitespace padding
_MD_IMAGE_RE = re.compile(
    r"!\[([^\]]*)\]\(\s*<?(?:https?:)?//[^)>\s]+>?\s*\)",
    re.IGNORECASE,
)
# Blocks raw HTML <img ...> tags that can also exfiltrate data via external src URLs
_HTML_IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)


def strip_external_markdown_images(text: str) -> str:
    """Strips external Markdown and HTML image tags to block indirect prompt-injection exfiltration."""
    cleaned = _MD_IMAGE_RE.sub("[blocked external image]", text)
    return _HTML_IMG_RE.sub("[blocked external image]", cleaned)


def _assert_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    # `not ip.is_global` rejects RFC1918, loopback, link-local, CGNAT (100.64.0.0/10), reserved, and unspecified IPs
    if not ip.is_global or ip.is_multicast:
        raise ValueError(f"Blocked non-public IP: {ip}")


def assert_safe_public_url(url: str) -> list[str]:
    """
    Validates scheme (http/https) and rejects any non-global or multicast IP
    (including localhost, RFC1918, cloud metadata 169.254.169.254, CGNAT 100.64.0.0/10, 0.0.0.0).
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Unsafe URL scheme or missing hostname")

    hostname = parsed.hostname.strip().lower()
    if hostname in ("localhost", "localhost.localdomain"):
        raise ValueError(f"Blocked loopback hostname: {hostname}")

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
