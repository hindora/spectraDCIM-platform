"""What the Power and Thermal pages have read for them, and how often.

Each entry is one read that answers for every site, room and intake source at
once. What is not here is read when asked: a rack, a picked window, a picked
day, the switches' own intake source.
"""

from __future__ import annotations

import json
from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import estate, read_ahead
from app.services import plant as plant_service
from app.services.read_ahead import Item

#: The range buttons of the trend charts (`RANGES` in ThermalTrend.tsx), the
#: one a page opens on first.
RANGES = ((7, "hour"), (1, "hour"), (30, "day"), (90, "day"))
HOUR, DAY = 3600, 86400


async def _plant(session: AsyncSession, view: str) -> dict[str, Any]:
    return {"": await plant_service.plant(session, view=view)}


def _trends(compute: Any, days: int, bucket: str) -> Item:
    """Hourly charts as often as the page asks again and the five-minute
    rollup moves; a daily one changes only by its newest day."""
    read = partial(compute, days=days, bucket=bucket)
    return (Item(read, 300, 900, HOUR) if bucket == "hour"
            else Item(read, 1800, 7200, DAY))


ITEMS: dict[str, Item] = {
    # The newest reading of each sensor, which is polled every one to four
    # minutes. First, because the other windows borrow from it (`thermal`).
    "thermal:now": Item(partial(estate.thermals, mode="now"), 45, 120),
    "thermal-trend:7:hour": _trends(estate.thermal_trends, 7, "hour"),
    "power-trend:7:hour": _trends(estate.power_trends, 7, "hour"),
    "plant:facility": Item(partial(_plant, view="facility"), 60, 180),
    "thermal:live": Item(partial(estate.thermals, mode="live"), 120, 300),
    # Today so far against yesterday: two days of every reading.
    "thermal:daily": Item(partial(estate.thermals, mode="daily"), 900, 3600, DAY),
    **{f"thermal-trend:{d}:{b}": _trends(estate.thermal_trends, d, b) for d, b in RANGES[1:]},
    **{f"power-trend:{d}:{b}": _trends(estate.power_trends, d, b) for d, b in RANGES[1:]},
    "plant:all": Item(partial(_plant, view="all"), 60, 180),
}


def scope(*, room: str | None = None, site: str | None = None) -> str:
    """The name a scope's answer is kept under. A room beats a site, as it
    does in the reads themselves."""
    return f"room:{room}" if room else f"site:{site}" if site else ""


async def thermal(mode: str, source: str) -> str | None:
    """The thermal table, with what is true NOW in it whatever its window.

    Open alarms and the cooling units' state are not of the window. A day's
    page is fifteen minutes old by design, and its alarm count would disagree
    with the list one click away, so both come from the NOW page.
    """
    page = await read_ahead.read(f"thermal:{mode}", source)
    if page is None or mode == "now":
        return page
    now = await read_ahead.read("thermal:now", source)
    if now is None:
        return page
    return read_ahead.encode(estate.with_present(json.loads(page), json.loads(now)))
