from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from random import uniform


def retry_after(value: str | None) -> float:
    if not value:
        return 0
    try:
        seconds = float(value)
    except ValueError:
        try:
            stamp = parsedate_to_datetime(value)
            seconds = (stamp - datetime.now(UTC)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return 0
    return max(0, seconds)


def backoff(attempt: int, server_delay: float = 0) -> float:
    return max(server_delay, 0.25 * 2 ** (attempt - 1) + uniform(0, 0.1))
