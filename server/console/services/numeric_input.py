"""Parse compact whole-number form values without changing stored units."""
import re
from decimal import Decimal


def parse_count(value: str, *, allow_k: bool = True) -> int:
    text = value.strip()
    pattern = r'[0-9]+(?:\.[0-9]+)?[kK]|[0-9]+' if allow_k else r'[0-9]+'
    if len(value) > 10 or not re.fullmatch(pattern, text):
        if not allow_k:
            raise ValueError('Enter a whole number using digits only, up to 10 characters.')
        raise ValueError('Enter a whole number or use k for thousands (for example, 0.2k = 200), up to 10 characters.')
    number = Decimal(text[:-1]) * 1000 if text.lower().endswith('k') else Decimal(text)
    if number != number.to_integral_value():
        raise ValueError('The expanded value must be a whole number.')
    return int(number)
