from datetime import datetime
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")


def moscow_time(value: datetime) -> datetime:
    # В старой базе timestamp уже хранит московское время, в новой — timestamptz.
    if value.tzinfo is None:
        return value.replace(tzinfo=MOSCOW)
    return value.astimezone(MOSCOW)
