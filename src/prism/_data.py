"""Explicit validation and JSON helpers for PRism's dataclasses (standard library only).

Every validator raises ValueError with a message naming the offending field.
Integers are checked strictly: `True` is not accepted where an int is required.
"""

from __future__ import annotations

import json
from dataclasses import fields, is_dataclass
from datetime import datetime
from typing import Any, Iterable, Optional


def require_choice(name: str, value: Any, allowed: Iterable[str]) -> Any:
    allowed = tuple(allowed)
    if value not in allowed:
        raise ValueError(f"{name} must be one of {list(allowed)}, got {value!r}")
    return value


def require_optional_choice(name: str, value: Any, allowed: Iterable[str]) -> Any:
    return None if value is None else require_choice(name, value, allowed)


def require_str(name: str, value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string, got {type(value).__name__}")
    return value


def require_optional_str(name: str, value: Any) -> Optional[str]:
    return None if value is None else require_str(name, value)


def require_int(name: str, value: Any, *, minimum: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {type(value).__name__}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    return value


def require_optional_int(name: str, value: Any, *, minimum: Optional[int] = None) -> Optional[int]:
    return None if value is None else require_int(name, value, minimum=minimum)


def require_number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {type(value).__name__}")
    return float(value)


def require_bool(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false, got {type(value).__name__}")
    return value


def require_dict(name: str, value: Any) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object, got {type(value).__name__}")
    return value


def require_list_of(name: str, value: Any, cls: type) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list, got {type(value).__name__}")
    for i, item in enumerate(value):
        if not isinstance(item, cls):
            raise ValueError(f"{name}[{i}] must be a {cls.__name__}, got {type(item).__name__}")
    return value


def need(data: dict, key: str) -> Any:
    """Fetch a required key from parsed JSON."""
    if key not in data:
        raise ValueError(f"missing required field {key!r}")
    return data[key]


def parse_datetime(name: str, value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an ISO-8601 string, got {type(value).__name__}")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{name} is not a valid ISO-8601 timestamp: {value!r}") from exc


def loads_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc


def to_jsonable(obj: Any) -> Any:
    """Recursively convert dataclasses, datetimes and tuples into JSON-friendly values."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    return obj


class Serializable:
    """Mixin giving a dataclass `.to_dict()` and `.to_json()`."""

    def to_dict(self) -> dict:
        return to_jsonable(self)

    def to_json(self, indent: Optional[int] = None) -> str:
        return json.dumps(to_jsonable(self), indent=indent)
