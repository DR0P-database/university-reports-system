from __future__ import annotations


class StorageUnavailable(RuntimeError):
    """Raised when a required database or projection cannot be reached."""

    def __init__(self, storage: str, message: str) -> None:
        super().__init__(message)
        self.storage = storage
