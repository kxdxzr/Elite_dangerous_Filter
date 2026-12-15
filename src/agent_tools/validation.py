"""Strict request validation shared by the operation adapters."""
import math


def _limit(table, key, default, minimum, maximum):
    value = (table or {}).get(key, default)
    if value is None and key in ('want', 'max_pages'):
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f'{key} must be an integer from {minimum} to {maximum}')
    return value


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{label} must be a finite number')
    return value


def _flag(table, key, default=False):
    value = table.get(key, default)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f'{key} must be a boolean')
    return value
