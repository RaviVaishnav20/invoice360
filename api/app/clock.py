"""The user's "today" (S-36.10, architecture §12).

Business dates are calendar days, so "this month" and "due tomorrow" depend on where the user is:
at 01:00 in Dubai on the 1st it is already the new month, while UTC is still on the last day of
the old one. The web app sends the browser's IANA time zone in `X-Time-Zone` on every API call;
a missing or unknown zone falls back to the app's home zone, Dubai.
"""

import datetime as dt
import re
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, Header

DEFAULT_TZ = ZoneInfo("Asia/Dubai")
TZ_HEADER = "X-Time-Zone"

# IANA names: "Asia/Kolkata", "America/Argentina/Buenos_Aires", "Etc/GMT+4", "UTC".
_ZONE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}")


def parse_time_zone(name: str | None) -> ZoneInfo:
    """The zone called `name`, or `DEFAULT_TZ` when it isn't a known IANA zone."""
    if not name or len(name) > 64 or not _ZONE_NAME.fullmatch(name):
        return DEFAULT_TZ
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return DEFAULT_TZ


def request_time_zone(
    x_time_zone: Annotated[str | None, Header(alias=TZ_HEADER)] = None,
) -> ZoneInfo:
    """The time zone of the browser that sent the request."""
    return parse_time_zone(x_time_zone)


UserTimeZone = Annotated[ZoneInfo, Depends(request_time_zone)]


def today_in(tz: dt.tzinfo, now: dt.datetime | None = None) -> dt.date:
    """The calendar day it is in `tz` at `now` (by default, now)."""
    return (now or dt.datetime.now(dt.UTC)).astimezone(tz).date()
