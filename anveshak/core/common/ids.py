import secrets
import time
import uuid


def uuid7() -> uuid.UUID:
    """Time-ordered UUID (RFC 9562). The standard library gains uuid7 only in Python 3.14."""
    value = (time.time_ns() // 1_000_000) << 80  # 48 bits: Unix time in milliseconds
    value |= 0x7 << 76  # version
    value |= secrets.randbits(12) << 64
    value |= 0b10 << 62  # variant
    value |= secrets.randbits(62)
    return uuid.UUID(int=value)
