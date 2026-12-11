"""Validation for HTTP endpoints supplied through configuration."""

from urllib.parse import urlsplit

from .errors import BenchmarkError


def checked_url(url):
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise BenchmarkError(2, "INVALID_URL", "请输入有效的 HTTP(S) URL") from None
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.fragment or port == 0):
        raise BenchmarkError(2, "INVALID_URL", "请输入有效的 HTTP(S) URL，凭据通过独立选项传入")
    return parts
