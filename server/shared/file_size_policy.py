"""Global indexing size policy shared by the Console and file workers.

read_limit_mb and save_limit_mb use the caller's PostgreSQL connection.
check_size enforces the same decimal-MB boundary on metadata and streamed bytes.
"""
from decimal import Decimal


BYTES_PER_MB = 1_000_000


class FileTooLarge(Exception):
    """Signal a policy skip with the observed byte count and configured byte limit."""

    def __init__(self, size: int, limit: int):
        self.size, self.limit = size, limit
        super().__init__(f"File is {Decimal(size) / BYTES_PER_MB:f} MB. The indexing limit is "
                         f"{Decimal(limit) / BYTES_PER_MB:f} MB.")


def check_size(size: int, limit: int | None) -> None:
    """Reject an invalid observation or a file strictly larger than the byte limit."""
    if type(size) is not int or size < 0:
        raise ValueError("Source did not report a valid file size.")
    if limit is not None and size > limit:
        raise FileTooLarge(size, limit)


def read_limit_mb(connection) -> int:
    """Read the current deployment-wide limit in whole decimal MB for this file."""
    return connection.execute("SELECT max_file_size_mb FROM indexing.file_size_settings WHERE singleton").fetchone()[0]


def save_limit_mb(connection, value: str) -> None:
    """Validate a Console form value and persist the whole-MB limit in PostgreSQL."""
    # The persisted PostgreSQL integer is signed and the unit is whole MB.
    value = value.strip().lstrip("0")
    if not value.isascii() or not value.isdecimal() or len(value) > 10 or not 1 <= int(value) <= 2147483647:
        raise ValueError("Enter a positive whole number of MB up to 2147483647.")
    connection.execute("UPDATE indexing.file_size_settings SET max_file_size_mb=%s WHERE singleton", (int(value),))
