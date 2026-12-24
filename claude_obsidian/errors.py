"""Layer-0 exception hierarchy shared across transaction, ledger, and lock modules."""

from __future__ import annotations

from .paths import shown_path


class ShortPathError(RuntimeError):
    """An error whose text may quote a system error, and with it a whole path."""

    def __str__(self) -> str:
        text = super().__str__()
        cause = self.__cause__
        for path in (getattr(cause, "filename", None), getattr(cause, "filename2", None)):
            if isinstance(path, str):
                text = text.replace(repr(path), f"'{shown_path(path)}'")
        return text


class TransactionError(ShortPathError):
    exit_code = 1

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class TransactionConflict(TransactionError):
    exit_code = 75


class TransactionValidationError(TransactionError):
    exit_code = 2


class TransactionRecoveryError(TransactionError):
    exit_code = 3


class TerminationRequested(BaseException):
    """Raised once on main-thread SIGTERM so cleanup and rollback finish cleanly."""


__all__ = [
    "ShortPathError",
    "TerminationRequested",
    "TransactionConflict",
    "TransactionError",
    "TransactionRecoveryError",
    "TransactionValidationError",
]
