"""Public, credential-free errors shared across module boundaries."""

from http import HTTPStatus


class AppError(Exception):
    def __init__(
        self, code: str, message: str, status_code: int = 400, *, details: dict[str, object] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details

    @property
    def retry_after(self) -> int | None:
        value = self.details.get('retry_after') if self.details else None
        return value if self.status_code == HTTPStatus.TOO_MANY_REQUESTS and type(value) is int and value > 0 else None
