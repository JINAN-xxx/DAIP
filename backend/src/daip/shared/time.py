from datetime import datetime, timezone
from zoneinfo import ZoneInfo

PLATFORM_TIMEZONE = ZoneInfo('Asia/Shanghai')


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def platform_time(now: datetime) -> dict[str, str]:
    return {
        'current_datetime': now.astimezone(PLATFORM_TIMEZONE).isoformat(timespec='seconds'),
        'timezone': PLATFORM_TIMEZONE.key,
    }
