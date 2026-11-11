"""Shared filename-extension contract and matching expression."""
import re
from typing import Annotated

from pydantic import AfterValidator, Field


def normalize_extensions(values):
    normalized = []
    for value in values:
        value = value.strip().lower().removeprefix('.')
        if not re.fullmatch(r'[a-z0-9_+\-]{1,32}', value):
            raise ValueError('Use filename extensions without wildcards or paths, for example jpg or jpeg')
        normalized.append(value)
    return sorted(set(normalized))


Extensions = Annotated[list[str], Field(max_length=20), AfterValidator(normalize_extensions)]
# Same expression as the migration's index. A leading dot alone is not a suffix.
EXTENSION_SQL = "lower(substring(d.file_name from '^.+[.]([^.]+)$'))"
