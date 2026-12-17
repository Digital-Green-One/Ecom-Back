class ApiError(Exception):
    """A domain error with a stable machine `code` and HTTP `status`.

    The API layer (Task 6) renders it as RFC 7807 `application/problem+json`.
    """

    def __init__(self, code: str, status: int, detail: str = "", extra: dict | None = None) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.status = status
        self.detail = detail
        self.extra = dict(extra) if extra else {}  # machine-readable fields merged into the body
