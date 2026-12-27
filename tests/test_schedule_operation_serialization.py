"""Concurrent schedule operations are serialized per client instance."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

from bsblan import (
    BSBLAN,
    BSBLANConfig,
    DaySchedule,
    ScheduleMapping,
    ScheduleMappings,
    ScheduleUpdate,
)


async def test_concurrent_schedule_writes_do_not_interleave() -> None:
    """One weekly update completes its day writes before another starts."""
    days = (
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    )
    heating = ScheduleMapping(
        **dict(zip(days, (f"{9000 + index}" for index in range(7)), strict=True))
    )
    hot_water = ScheduleMapping(
        **dict(zip(days, (f"{9100 + index}" for index in range(7)), strict=True))
    )
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_mappings=ScheduleMappings(
                heating={1: heating}, hot_water=hot_water
            ),
            schedule_profiles=(),
        )
    )
    calls: list[str] = []
    active = 0
    peak_active = 0
    day = DaySchedule.from_bsblan_format("06:00-08:00")
    update = ScheduleUpdate(monday=day, tuesday=day)

    async def request(**kwargs: Any) -> dict[str, Any]:
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        calls.append(kwargs["data"]["Parameter"])
        await asyncio.sleep(0)
        active -= 1
        param = kwargs["data"]["Parameter"]
        return {param: {"status": 1}}

    client._request = AsyncMock(side_effect=request)

    await asyncio.gather(
        client.set_heating_schedule(update),
        client.set_hot_water_schedule(update),
    )

    assert peak_active == 1
    assert calls in [
        [heating.monday, heating.tuesday, hot_water.monday, hot_water.tuesday],
        [hot_water.monday, hot_water.tuesday, heating.monday, heating.tuesday],
    ]
