"""Classify preflight failures without exposing engine responses or local paths."""


class PreflightError(RuntimeError):
    """An unavailable prerequisite, preserving the runtime-error contract."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class EndpointError(ValueError):
    """An unsupported local endpoint, preserving the value-error contract."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class PreflightTimeout(TimeoutError):
    """An unconfirmed observation, preserving the timeout-error contract."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)
