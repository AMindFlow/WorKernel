"""Stable error contract shared by the runtime boundaries."""


class WorKernelError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        self.code = code
        self.message = message
        self.details = {} if details is None else dict(details)
        super().__init__(message)
