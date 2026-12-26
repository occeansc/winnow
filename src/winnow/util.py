"""Small, dependency-free helpers shared across Winnow."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


class WinnowError(RuntimeError):
    """A condition the operator must act on. Never swallowed."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WinnowError(f"unreadable JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise WinnowError(f"JSON root must be an object: {path}")
    return value


def dump_json(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def atomic_write(path: Path, data: bytes) -> None:
    """Write via temp file + fsync + rename so readers never see a partial file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o644)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def parse_date(value: object, field: str = "date") -> dt.date:
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError as exc:
        raise WinnowError(f"{field} must be YYYY-MM-DD, got {value!r}") from exc


def parse_instant(value: object, field: str = "timestamp") -> dt.datetime:
    """Parse an ISO-8601 instant. Naive values are rejected: ambiguity is a bug."""
    try:
        moment = dt.datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise WinnowError(f"{field} must be an ISO-8601 timestamp, got {value!r}") from exc
    if moment.tzinfo is None:
        raise WinnowError(f"{field} must carry a UTC offset")
    return moment


def today_et(now: dt.datetime | None = None) -> dt.date:
    moment = now or dt.datetime.now(dt.timezone.utc)
    return moment.astimezone(ET).date()


def squash(value: object) -> str:
    return " ".join(str(value or "").split())


EDITION_ID = re.compile(r"^\d{4}-\d{2}-\d{2}(?:-r[1-9]\d*)?$")
TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
