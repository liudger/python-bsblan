"""The default schedule layout for controllers without a specific profile."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from bsblan import (
    BSBLAN,
    BSBLANConfig,
    BSBLANConnectionError,
    BSBLANError,
    BSBLANScheduleProbeError,
    DaySchedule,
    ScheduleMapping,
    ScheduleMappings,
    ScheduleUpdate,
)
from bsblan._schedule_default import (
    WEEKDAY_NAMES,
    default_profiles,
    has_time_switch_category,
)
from bsblan.exceptions import BSBLANMalformedResponseError
from bsblan.schedules import WEEKDAYS
from tests.test_schedule_profiles import entity

GROUPS = {("heating", 1): 501, ("heating", 2): 521, ("hot_water", None): 561}
CATEGORIES = {
    str(number): {
        "name": f"program {number}",
        "min": base,
        "max": base + 15,
        "dev_id": 0,
    }
    for number, base in enumerate((501, 521, 561), start=1)
}


def ids(base: int, *, decimal: bool) -> list[str]:
    """Return the seven weekday IDs of one group."""
    if decimal:
        return [str(base), *(f"{base}.{day}" for day in range(1, 7))]
    return [str(base + day) for day in range(7)]


def week(language: str = "de", *, decimal: bool = False) -> dict[str, str]:
    """Map every weekday ID of all groups to its translated name."""
    return {
        param: name
        for base in GROUPS.values()
        for param, name in zip(
            ids(base, decimal=decimal), WEEKDAY_NAMES[language], strict=True
        )
    }


class FakeDevice:
    """Answer the requests of an adapter that has no specific profile."""

    def __init__(self, rows: dict[str, str] | None = None, **ji: Any) -> None:
        """Start with a readable, writable controller."""
        self.rows = week() if rows is None else rows
        self.categories: Any = CATEGORIES
        self.controller = {
            "6224": entity("RVS43.222/100", dataType=7),
            "6225": entity("162", dataType=0),
            "6226": entity("100", dataType=0),
        }
        self.ji = {
            "name": "test",
            "version": "test-build",
            "MAC": "test",
            "uptime": 0,
            "bus": "BSB",
            "busdest": 0,
            "buswritable": 1,
            **ji,
        }
        self.calls: list[str] = []
        self.value_permission = True
        self.structure_permission = True
        self.broken: dict[str, dict[str, Any]] = {}
        self.values: dict[str, str] = {}

    def request(
        self,
        params: dict[str, str] | None = None,
        *,
        base_path: str = "/JQ",
        data: dict[str, Any] | None = None,
    ) -> Any:
        """Serve one request from the current fake state."""
        if base_path == "/JS":
            assert data is not None
            self.calls.append("/JS")
            return {data["Parameter"]: {"status": 1}}
        if base_path == "/JI":
            self.calls.append("/JI")
            return self.ji
        if base_path == "/JK=ALL":
            self.calls.append("/JK=ALL")
            return self.categories
        if base_path.startswith("/JC="):
            self.calls.append(base_path)
            return {
                param: {
                    "name": self.rows[param],
                    "dataType": 9,
                    "destination": 0,
                    "error": 0,
                    **(
                        {"readwrite": 0}
                        if self.structure_permission or "," not in base_path
                        else {}
                    ),
                    **self.broken.get(param, {}),
                }
                for param in base_path[4:].split(",")
                if param in self.rows
            }
        assert params is not None
        requested = params["Parameter"].split(",")
        if requested == ["6224", "6225", "6226"]:
            return self.controller
        self.calls.append("/JQ")
        extra = {"readwrite": 0} if self.value_permission else {}
        return {
            param: entity(self.values.get(param, "06:00-08:00"), **extra)
            for param in requested
        }


def client_for(device: FakeDevice, **config: Any) -> BSBLAN:
    """Build a client whose transport is the fake device."""
    client = BSBLAN(BSBLANConfig(host="example.com", **config))
    client._request = AsyncMock(side_effect=device.request)
    return client


def test_default_profiles_cover_each_language_and_layout() -> None:
    """Every language gets an integer and a decimal declaration."""
    built = default_profiles("BSB", 0)

    assert len(built) == 2 * len(WEEKDAY_NAMES) == 16
    decimal = next(p for p in built if p.id == "default-decimal-en")
    assert decimal.mappings.heating[2].tuesday == "521.1"
    assert dict(decimal.table_parameters)["521.1"] == "Tuesday"
    assert decimal.identity.firmware_version is None


def test_weekday_markers_are_unique_across_languages() -> None:
    """Marker selection relies on one language per Tuesday name."""
    tuesdays = [names[1] for names in WEEKDAY_NAMES.values()]

    assert len(set(tuesdays)) == len(tuesdays)


@pytest.mark.parametrize(
    ("low", "high", "found"),
    [
        (501, 516, True),
        (501, 507, True),
        (501, 501.6, True),
        (501, 501.5, False),
        (500, 516, False),
    ],
)
def test_category_must_start_at_base_and_cover_the_week(
    low: float, high: float, *, found: bool
) -> None:
    """A category starts at the base ID and can hold a decimal or integer week."""
    response = {
        "1": {"name": "x", "min": low, "max": high, "dev_id": 0},
        "2": {"name": "other", "min": 1301, "max": 1301.2, "dev_id": 0},
    }

    assert has_time_switch_category(response, 501, 0) is found


@pytest.mark.parametrize(
    "category",
    [{"name": "x"}, {"min": 501, "max": "516"}, {"min": True, "max": 516}, None],
)
def test_category_without_integer_bounds_is_malformed(category: object) -> None:
    """Unreadable category bounds never count as absent evidence."""
    with pytest.raises(BSBLANMalformedResponseError):
        has_time_switch_category({"1": category}, 501, 0)


async def test_unknown_controller_uses_default() -> None:
    """All three groups work without any configuration."""
    device = FakeDevice()

    groups = await client_for(device).discover_schedules()

    assert [group.status for group in groups] == ["enabled"] * 3
    assert {group.source for group in groups} == {"default"}
    assert device.calls.count("/JK=ALL") == 1


async def test_default_prefers_decimal() -> None:
    """A matching decimal marker wins over a matching integer marker."""
    device = FakeDevice({**week(), **week(decimal=True)})
    client = client_for(device)

    snapshots = [
        await client.heating_schedule(circuit=1),
        await client.heating_schedule(circuit=2),
        await client.hot_water_schedule(),
    ]

    assert [snapshot.days[1].parameter_id for snapshot in snapshots] == [
        "501.1",
        "521.1",
        "561.1",
    ]


async def test_missing_category_disables_only_that_group() -> None:
    """Groups are enabled independently."""
    device = FakeDevice()
    device.categories = {k: v for k, v in CATEGORIES.items() if v["min"] != 521}

    groups = await client_for(device).discover_schedules()

    assert [group.enabled for group in groups] == [True, False, True]
    assert groups[1].reason == "category_missing"


async def test_mixed_languages_are_rejected() -> None:
    """One week has to be named in a single language."""
    rows = week("en")
    rows["505"] = WEEKDAY_NAMES["de"][4]

    groups = await client_for(FakeDevice(rows)).discover_schedules()

    assert groups[0].status == "incompatible"


async def test_unreadable_controller_fields_still_allow_default() -> None:
    """The default does not depend on the controller identity."""
    device = FakeDevice()
    device.controller["6224"] = entity(None, error=7)

    groups = await client_for(device).discover_schedules()

    assert groups[0].source == "default"


async def test_incomplete_identity_never_falls_back() -> None:
    """A temporary identity gap could hide a matching specific profile."""
    device = FakeDevice()
    del device.controller["6225"]

    groups = await client_for(device).discover_schedules()

    assert groups[0].status == "retry"
    assert "/JK=ALL" not in device.calls


async def test_matching_specific_profile_never_falls_back() -> None:
    """A known controller with an unexpected layout stays disabled."""
    device = FakeDevice()
    device.controller = {
        "6224": entity("RVS21.831F/127", dataType=7),
        "6225": entity("211", dataType=0),
        "6226": entity("127", dataType=0),
    }

    groups = await client_for(device).discover_schedules()

    assert not any(group.enabled for group in groups)
    assert "/JK=ALL" not in device.calls


@pytest.mark.parametrize(
    "config",
    [
        {"schedule_default": False},
        {"schedule_profiles": ()},
        {"schedule_table": "asserted"},
    ],
)
async def test_default_is_off(config: dict[str, Any]) -> None:
    """Each opt-out prevents the fallback."""
    device = FakeDevice()

    groups = await client_for(device, **config).discover_schedules()

    assert not any(group.enabled for group in groups)
    assert "/JK=ALL" not in device.calls


@pytest.mark.parametrize("ji", [{"bus": "PPS"}, {"busdest": None}])
async def test_unsupported_bus_sends_no_category_request(ji: dict[str, Any]) -> None:
    """The default needs a BSB or LPB destination."""
    device = FakeDevice(**ji)

    groups = await client_for(device).discover_schedules()

    assert not any(group.enabled for group in groups)
    assert "/JK=ALL" not in device.calls


@pytest.mark.parametrize("categories", [[], {"1": {"min": 501}}])
async def test_malformed_category_response_raises(categories: Any) -> None:
    """Unreadable category data propagates unchanged."""
    device = FakeDevice()
    device.categories = categories

    client = client_for(device)

    with pytest.raises(BSBLANMalformedResponseError):
        await client.discover_schedules()


CHANGE = ScheduleUpdate(monday=DaySchedule.from_bsblan_format("07:00-09:00"))


async def test_default_write_reprobes_before_writing() -> None:
    """A write never relies on the cached default mapping."""
    device = FakeDevice()
    client = client_for(device)
    await client.heating_schedule()
    device.calls.clear()

    await client.set_heating_schedule(CHANGE)

    assert device.calls.index("/JK=ALL") < device.calls.index("/JS")
    assert any(call.startswith("/JC=") for call in device.calls)
    assert device.calls.count("/JS") == 1


async def test_default_write_stops_on_changed_row() -> None:
    """A renamed weekday blocks the write."""
    device = FakeDevice()
    client = client_for(device)
    await client.heating_schedule()
    device.rows["501"] = "Other"

    with pytest.raises(BSBLANError):
        await client.set_heating_schedule(CHANGE)

    assert "/JS" not in device.calls


def rename_after_first_full_probe(device: FakeDevice) -> None:
    """Change Monday only for the later permission probe."""
    original = device.request

    def request(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("base_path") == "/JC=501":
            device.rows["501"] = "Other"
        return original(*args, **kwargs)

    device.request = request  # type: ignore[method-assign]


async def test_default_permission_fallback_validates_layout() -> None:
    """A contradicting permission row is not accepted as permission."""
    device = FakeDevice(buswritable=0)
    device.value_permission = False
    rename_after_first_full_probe(device)
    client = client_for(device)
    # Without JC flags on the full probe the setter must ask for them again.
    device.structure_permission = False

    with pytest.raises(BSBLANScheduleProbeError):
        await client.set_heating_schedule(CHANGE)

    assert "/JS" not in device.calls


async def test_default_permission_fallback_allows_matching_row() -> None:
    """A consistent permission row lets the write through."""
    device = FakeDevice(buswritable=0)
    device.value_permission = False
    device.structure_permission = False

    await client_for(device).set_heating_schedule(CHANGE)

    assert "/JC=501" in device.calls
    assert device.calls[-1] == "/JS"


async def test_contradicting_row_revokes_cached_default() -> None:
    """A permission probe for another group invalidates the cached default."""
    device = FakeDevice(buswritable=0)
    shared = ScheduleMapping(
        **dict(zip(WEEKDAYS, ["501", *ids(521, decimal=False)[1:]], strict=True))
    )
    client = client_for(device, schedule_mappings=ScheduleMappings(heating={2: shared}))
    await client.heating_schedule()
    device.value_permission = False
    device.rows["501"] = "Other"
    await client.set_heating_schedule(CHANGE, circuit=2)
    device.calls.clear()

    with pytest.raises(BSBLANError):
        await client.heating_schedule()

    assert "/JI" in device.calls


@pytest.mark.parametrize("field", ["6224", "6225", "6226"])
async def test_identity_without_data_type_never_falls_back(field: str) -> None:
    """A truncated identity row could hide a matching specific profile."""
    device = FakeDevice()
    del device.controller[field]["dataType"]

    groups = await client_for(device).discover_schedules()

    assert groups[0].status == "retry"
    assert "/JK=ALL" not in device.calls


@pytest.mark.parametrize(
    "broken", [{"error": 1}, {"destination": None}, {"dataType": None}]
)
async def test_inconclusive_decimal_marker_blocks_integer_write(
    broken: dict[str, Any],
) -> None:
    """An unreadable preferred marker is not evidence for the integer layout."""
    device = FakeDevice({**week(), **week(decimal=True)})
    device.broken = {"501.1": broken}

    client = client_for(device)

    with pytest.raises(BSBLANScheduleProbeError):
        await client.set_heating_schedule(CHANGE)

    assert "/JS" not in device.calls


async def test_unparsable_value_disables_default_group() -> None:
    """Programs the library cannot read back must not be writable."""
    device = FakeDevice()
    device.values = {"503": "not a schedule"}
    client = client_for(device)

    groups = await client.discover_schedules()
    with pytest.raises(BSBLANError):
        await client.set_heating_schedule(CHANGE)

    assert groups[0].status == "incompatible"
    assert groups[1].enabled
    assert "/JS" not in device.calls


def http_client(device: FakeDevice, status: int, **config: Any) -> BSBLAN:
    """Use the real request path, answering /JK with an HTTP error."""
    client = BSBLAN(BSBLANConfig(host="example.com", **config))

    async def send(
        _method: str,
        base_path: str,
        data: dict[str, Any] | None,
        params: dict[str, str] | None,
    ) -> Any:
        if base_path == "/JK=ALL":
            raise aiohttp.ClientResponseError(MagicMock(), (), status=status)
        return device.request(params, base_path=base_path, data=data)

    client._transport.request_with_retry = send  # type: ignore[method-assign]
    return client


async def test_missing_category_endpoint_keeps_manual_groups() -> None:
    """An adapter without /JK only loses the default."""
    manual = ScheduleMapping(
        **dict(zip(WEEKDAYS, ids(501, decimal=False), strict=True))
    )
    client = http_client(
        FakeDevice(), 404, schedule_mappings=ScheduleMappings(heating={1: manual})
    )

    groups = await client.discover_schedules()

    assert groups[0].source == "manual"
    assert [group.reason for group in groups[1:]] == ["category_unsupported"] * 2


async def test_failing_category_request_still_raises() -> None:
    """Server errors stay connection errors, not an unsupported layout."""
    client = http_client(FakeDevice(), 500)

    with pytest.raises(BSBLANConnectionError):
        await client.discover_schedules()


@pytest.mark.parametrize("enabled", [True, False])
async def test_custom_registry_keeps_default_unless_disabled(*, enabled: bool) -> None:
    """A nonempty registry is not an allowlist."""
    other = default_profiles("LPB", 99)[0]
    client = client_for(
        FakeDevice(), schedule_profiles=(other,), schedule_default=enabled
    )

    groups = await client.discover_schedules()

    assert groups[0].enabled is enabled


@pytest.mark.parametrize("dev_id", [6, None])
async def test_category_of_another_destination_is_ignored(
    dev_id: int | None,
) -> None:
    """An LPB listing must not borrow another device's time-switch program."""
    device = FakeDevice()
    device.categories = {
        key: {**category, "dev_id": dev_id}
        if dev_id is not None
        else {k: v for k, v in category.items() if k != "dev_id"}
        for key, category in CATEGORIES.items()
    }

    groups = await client_for(device).discover_schedules()

    assert [group.reason for group in groups] == ["category_missing"] * 3


async def test_missing_category_endpoint_is_asked_once() -> None:
    """The unsupported answer is reused for the other groups."""
    client = http_client(FakeDevice(), 404)
    send = AsyncMock(side_effect=client._transport.request_with_retry)
    client._transport.request_with_retry = send  # type: ignore[method-assign]

    groups = await client.discover_schedules()

    assert [group.reason for group in groups] == ["category_unsupported"] * 3
    assert [call.args[1] for call in send.await_args_list].count("/JK=ALL") == 1
