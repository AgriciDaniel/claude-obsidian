"""Layer-0 exception hierarchy shared across transaction, ledger, and lock modules."""

from __future__ import annotations


class TransactionError(RuntimeError):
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
    "TerminationRequested",
    "TransactionConflict",
    "TransactionError",
    "TransactionRecoveryError",
    "TransactionValidationError",
]
