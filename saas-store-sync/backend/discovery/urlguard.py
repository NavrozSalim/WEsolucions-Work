"""Only marketplace web URLs may be fetched by discovery jobs (blocks SSRF to internal hosts)."""
from urllib.parse import urlsplit

from .columns import HOSTS

_ALLOWED_DOMAINS = tuple(sorted({urlsplit(h).hostname.removeprefix('www.') for h in HOSTS.values()}))


def is_allowed_url(url: str) -> bool:
    try:
        parts = urlsplit(str(url or '').strip())
        host = (parts.hostname or '').lower().rstrip('.')
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in ('http', 'https') or not host or parts.username or parts.password:
        return False
    if port not in (None, 80, 443):
        return False
    return any(host == d or host.endswith('.' + d) for d in _ALLOWED_DOMAINS)
