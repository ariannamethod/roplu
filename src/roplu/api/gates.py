"""Request and response policy for the read-only loopback interface."""


def _valid_port(port: int) -> bool:
    return type(port) is int and 1 <= port <= 65535


def allowed_host(value: str, port: int) -> bool:
    """Accept only the two local authorities with the actual bound port."""
    return (
        _valid_port(port)
        and isinstance(value, str)
        and value.isascii()
        and value.lower() in (f"127.0.0.1:{port}", f"localhost:{port}")
    )


def allowed_origin(value: str | None, port: int) -> bool:
    """GET clients may omit Origin. A supplied origin must use local HTTP."""
    if value is None:
        return _valid_port(port)
    scheme, _, host = value.partition("://")
    return scheme.lower() == "http" and allowed_host(host, port)


def headers() -> dict[str, str]:
    """Return a fresh set of headers for all responses, including errors."""
    return {
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'"
        ),
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
    }
