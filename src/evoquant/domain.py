from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from uuid import uuid4


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class Market(str, Enum):
    US = "US"
    CN = "CN"
    CRYPTO = "CRYPTO"


class SignalSide(str, Enum):
    BUY = "buy"
    HOLD = "hold"
    SELL = "sell"
