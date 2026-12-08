class HISError(Exception):
    """An expected failure with a stable code. Messages never contain caller data."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
