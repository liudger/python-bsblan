"""Source-backed profile selection uses predefined roles, never label inference."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from bsblan import (
    BSBLAN,
    STANDARD_SCHEDULE_PROFILES,
    BSBLANConfig,
    BSBLANConnectionError,
    BSBLANMalformedResponseError,
    BSBLANScheduleMappingError,
    BSBLANScheduleProbeError,
    BSBLANUnsupportedFeatureError,
    DaySchedule,
    ScheduleMappings,
    ScheduleProfile,
    ScheduleUpdate,
)
from bsblan._schedule_profiles import _TableProbeCache
from tests import load_fixture
from tests.test_schedule_profiles import entity

EVIDENCE = json.loads(load_fixture("rvs21_schedule_profile.json"))
DECIMAL_EVIDENCE = json.loads(load_fixture("rvs21_decimal_schedule_profile.json"))
HC = tuple(EVIDENCE["heating_1"]["ids"])
HC2 = tuple(str(521 + index) for index in range(7))
DHW = tuple(EVIDENCE["hot_water"]["ids"])
HC_DECIMAL = tuple(DECIMAL_EVIDENCE["heating_1"]["ids"])
DHW_DECIMAL = tuple(DECIMAL_EVIDENCE["hot_water"]["ids"])
FR_NAMES = tuple(DECIMAL_EVIDENCE["names"])


def device(**changes: Any) -> dict[str, Any]:
    """Use a synthetic MAC/uptime with the verified public installation scope."""
    return {
        "name": "test",
        "version": EVIDENCE["identity"]["firmware_version"],
        "MAC": "test",
        "uptime": 0,
        "bus": "BSB",
        "busdest": 0,
        "buswritable": 0,
        **changes,
    }


def controller(**changes: str) -> dict[str, Any]:
    """Build raw scope data independently of adapter version."""
    return {
        "6224": entity(changes.get("controller", "RVS21.831F/127"), dataType=7),
        "6225": entity(changes.get("family", "211"), dataType=0),
        "6226": entity(changes.get("variant", "127"), dataType=0),
    }


def structure(
    ids: tuple[str, ...] = HC,
    names: tuple[str, ...] | None = None,
    *,
    decimal: bool = False,
) -> dict[str, Any]:
    """Build a synthetic /JC structure without live program values."""
    selected_names = names or (FR_NAMES if decimal else tuple(EVIDENCE["names"]))
    structure_metadata = {"dataType": 9, "destination": 0, "readwrite": 0}
    return {
        param: {"name": name, **structure_metadata}
        for param, name in zip(ids, selected_names, strict=True)
    }


def values(ids: tuple[str, ...] = HC) -> dict[str, Any]:
    """Use synthetic interval values and explicit permissions in transport tests."""
    return {param: entity("06:00-08:00", readwrite=0) for param in ids}


def marker_probe(
    kind: str, circuit: int | None, *, decimal: bool
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """Model one Tuesday-ID marker response for a selected table layout."""
    if kind == "heating" and circuit == 1:
        markers = (HC_DECIMAL[1], HC[1])
        selected = HC_DECIMAL[1] if decimal else HC[1]
    elif kind == "heating" and circuit == 2:
        markers = (HC2[1],)
        selected = HC2[1]
    elif kind == "hot_water":
        markers = (DHW_DECIMAL[1], DHW[1])
        selected = DHW_DECIMAL[1] if decimal else DHW[1]
    else:
        msg = "unexpected schedule group"
        raise AssertionError(msg)
    name = FR_NAMES[1] if decimal else str(EVIDENCE["names"][1])
    return markers, structure((selected,), (name,), decimal=decimal)


def integer_layout_probes(kind: str, circuit: int | None) -> tuple[dict[str, Any], ...]:
    """Return marker-first integer probes for one schedule group."""
    _, marker = marker_probe(kind, circuit, decimal=False)
    if kind == "heating" and circuit == 1:
        return marker, structure(HC)
    if kind == "heating" and circuit == 2:
        return marker, structure(HC2)
    if kind == "hot_water":
        return marker, structure(DHW)
    msg = "unexpected schedule group"
    raise AssertionError(msg)


def decimal_layout_probes(kind: str, circuit: int | None) -> tuple[dict[str, Any], ...]:
    """Return marker-first decimal probes for one schedule group."""
    _, marker = marker_probe(kind, circuit, decimal=True)
    if kind == "heating" and circuit == 1:
        return marker, structure(HC_DECIMAL, decimal=True)
    if kind == "heating" and circuit == 2:
        return marker, structure(HC2, decimal=True)
    if kind == "hot_water":
        return marker, structure(DHW_DECIMAL, decimal=True)
    msg = "unexpected schedule group"
    raise AssertionError(msg)


def integer_profile() -> ScheduleProfile:
    """Select the source-backed integer installation profile."""
    return next(
        profile for profile in STANDARD_SCHEDULE_PROFILES if "integer" in profile.id
    )


def decimal_profile() -> ScheduleProfile:
    """Select the issue-confirmed decimal installation profile."""
    return next(
        profile for profile in STANDARD_SCHEDULE_PROFILES if "decimal" in profile.id
    )


def standard() -> ScheduleProfile:
    """Require the source-backed integer profile."""
    return integer_profile()


def test_standard_profiles_cover_integer_and_decimal_groups() -> None:
    """Protect exact weekday IDs and installation scopes for each profile."""
    assert len(STANDARD_SCHEDULE_PROFILES) == 2

    integer = integer_profile()
    assert integer.identity.model_dump() == {
        **EVIDENCE["identity"],
        "firmware_version": None,
    }
    assert tuple(integer.mappings.heating[1].model_dump().values()) == HC
    assert tuple(integer.mappings.heating[2].model_dump().values()) == HC2
    assert integer.mappings.hot_water is not None
    assert tuple(integer.mappings.hot_water.model_dump().values()) == DHW
    assert dict(integer.table_parameters) == {
        **dict(zip(HC, EVIDENCE["names"], strict=True)),
        **dict(zip(HC2, EVIDENCE["names"], strict=True)),
        **dict(zip(DHW, EVIDENCE["names"], strict=True)),
    }

    decimal = decimal_profile()
    assert decimal.identity.model_dump() == {
        **DECIMAL_EVIDENCE["identity"],
        "firmware_version": None,
    }
    assert tuple(decimal.mappings.heating[1].model_dump().values()) == HC_DECIMAL
    assert tuple(decimal.mappings.heating[2].model_dump().values()) == HC2
    assert decimal.mappings.hot_water is not None
    assert tuple(decimal.mappings.hot_water.model_dump().values()) == DHW_DECIMAL
    assert dict(decimal.table_parameters) == {
        **dict(zip(HC_DECIMAL, FR_NAMES, strict=True)),
        **dict(zip(HC2, FR_NAMES, strict=True)),
        **dict(zip(DHW_DECIMAL, FR_NAMES, strict=True)),
    }
    assert "rvs21" in integer.evidence.lower()
    assert decimal.evidence == "docs/schedule-profiles.md#decimal-rvs21-profile"


@pytest.mark.parametrize("bad", [(), (("501", "Monday"),), (("501", " "),)])
def test_incomplete_or_blank_declared_signature_is_rejected(
    bad: Any,
) -> None:
    """Wildcard firmware profiles require a complete nonempty table signature."""
    data = standard().model_dump()
    data["table_parameters"] = bad
    with pytest.raises(ValidationError):
        ScheduleProfile.model_validate(data)


@pytest.mark.parametrize(
    "version", [EVIDENCE["identity"]["firmware_version"], "other-build"]
)
async def test_integer_discovery_enables_hc1_hc2_and_dhw(version: str) -> None:
    """Integer marker/layout checks work independently of adapter version."""
    marker_hc1, marker_hc1_data = marker_probe("heating", 1, decimal=False)
    marker_hc2, marker_hc2_data = marker_probe("heating", 2, decimal=False)
    marker_dhw, marker_dhw_data = marker_probe("hot_water", None, decimal=False)
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(version=version),
            controller(),
            marker_hc1_data,
            structure(HC),
            values(HC),
            marker_hc2_data,
            structure(HC2),
            values(HC2),
            marker_dhw_data,
            structure(DHW),
            values(DHW),
        ]
    )
    result = await client.discover_schedules()
    assert [(a.kind, a.circuit, a.status) for a in result] == [
        ("heating", 1, "enabled"),
        ("heating", 2, "enabled"),
        ("hot_water", None, "enabled"),
    ]
    assert [item.profile_id for item in result] == [standard().id] * 3
    assert client.config.schedule_mappings == ScheduleMappings()
    assert client.config.schedule_table is None
    assert [call.kwargs for call in client._request.await_args_list] == [
        {"base_path": "/JI"},
        {"params": {"Parameter": "6224,6225,6226"}},
        {"base_path": "/JC=" + ",".join(marker_hc1)},
        {"base_path": "/JC=" + ",".join(HC)},
        {"params": {"Parameter": ",".join(HC)}},
        {"base_path": "/JC=" + ",".join(marker_hc2)},
        {"base_path": "/JC=" + ",".join(HC2)},
        {"params": {"Parameter": ",".join(HC2)}},
        {"base_path": "/JC=" + ",".join(marker_dhw)},
        {"base_path": "/JC=" + ",".join(DHW)},
        {"params": {"Parameter": ",".join(DHW)}},
    ]


@pytest.mark.parametrize(
    "version",
    [DECIMAL_EVIDENCE["identity"]["firmware_version"], "another-adapter-build"],
)
async def test_decimal_discovery_uses_decimal_hc1_dhw_and_integer_hc2(
    version: str,
) -> None:
    """Decimal markers select decimal HC1/DHW and integer HC2, not firmware."""
    marker_hc1, marker_hc1_data = marker_probe("heating", 1, decimal=True)
    marker_hc2, marker_hc2_data = marker_probe("heating", 2, decimal=True)
    marker_dhw, marker_dhw_data = marker_probe("hot_water", None, decimal=True)
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(version=version),
            controller(),
            marker_hc1_data,
            structure(HC_DECIMAL, decimal=True),
            values(HC_DECIMAL),
            marker_hc2_data,
            structure(HC2, decimal=True),
            values(HC2),
            marker_dhw_data,
            structure(DHW_DECIMAL, decimal=True),
            values(DHW_DECIMAL),
        ]
    )
    result = await client.discover_schedules()
    assert [(a.kind, a.circuit, a.status) for a in result] == [
        ("heating", 1, "enabled"),
        ("heating", 2, "enabled"),
        ("hot_water", None, "enabled"),
    ]
    assert [item.profile_id for item in result] == [decimal_profile().id] * 3
    assert [call.kwargs for call in client._request.await_args_list] == [
        {"base_path": "/JI"},
        {"params": {"Parameter": "6224,6225,6226"}},
        {"base_path": "/JC=" + ",".join(marker_hc1)},
        {"base_path": "/JC=" + ",".join(HC_DECIMAL)},
        {"params": {"Parameter": ",".join(HC_DECIMAL)}},
        {"base_path": "/JC=" + ",".join(marker_hc2)},
        {"base_path": "/JC=" + ",".join(HC2)},
        {"params": {"Parameter": ",".join(HC2)}},
        {"base_path": "/JC=" + ",".join(marker_dhw)},
        {"base_path": "/JC=" + ",".join(DHW_DECIMAL)},
        {"params": {"Parameter": ",".join(DHW_DECIMAL)}},
    ]


async def test_marker_selector_prefers_decimal_when_both_markers_match() -> None:
    """A matching decimal Tuesday marker wins over a matching integer marker."""
    marker = {
        **structure((HC_DECIMAL[1],), (FR_NAMES[1],), decimal=True),
        **structure((HC[1],), (EVIDENCE["names"][1],)),
    }
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(),
            controller(),
            marker,
            structure(HC_DECIMAL, decimal=True),
            values(HC_DECIMAL),
        ]
    )

    snapshot = await client.heating_schedule()

    assert tuple(day.parameter_id for day in snapshot.days) == HC_DECIMAL
    assert [call.kwargs for call in client._request.await_args_list] == [
        {"base_path": "/JI"},
        {"params": {"Parameter": "6224,6225,6226"}},
        {"base_path": "/JC=501.1,502"},
        {"base_path": "/JC=" + ",".join(HC_DECIMAL)},
        {"params": {"Parameter": ",".join(HC_DECIMAL)}},
    ]


async def test_marker_selector_falls_back_to_integer_when_decimal_marker_missing() -> (
    None
):
    """A unique integer Tuesday marker is selected when decimal evidence is absent."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(),
            controller(),
            structure((HC[1],), (EVIDENCE["names"][1],)),
            structure(HC),
            values(HC),
        ]
    )

    snapshot = await client.heating_schedule()

    assert tuple(day.parameter_id for day in snapshot.days) == HC


async def test_marker_selector_returns_retry_for_incomplete_marker_probe() -> None:
    """Missing marker rows remain retryable and skip seven-day signature probes."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(side_effect=[device(), controller(), {}])

    with pytest.raises(BSBLANScheduleProbeError, match="table_incomplete"):
        await client.heating_schedule()

    assert [call.kwargs for call in client._request.await_args_list] == [
        {"base_path": "/JI"},
        {"params": {"Parameter": "6224,6225,6226"}},
        {"base_path": "/JC=501.1,502"},
    ]


async def test_hc2_marker_probe_uses_integer_id_only() -> None:
    """HC2 marker discovery probes only ID 522 and selects by weekday label."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(version=DECIMAL_EVIDENCE["identity"]["firmware_version"]),
            controller(),
            structure((HC2[1],), (FR_NAMES[1],), decimal=True),
            structure(HC2, decimal=True),
            values(HC2),
        ]
    )

    snapshot = await client.heating_schedule(circuit=2)

    assert tuple(day.parameter_id for day in snapshot.days) == HC2
    assert client._request.await_args_list[2].kwargs == {"base_path": "/JC=522"}


DECIMAL_PROFILE_GROUPS = (
    ("heating", 1, HC_DECIMAL),
    ("heating", 2, HC2),
    ("hot_water", None, DHW_DECIMAL),
)


@pytest.mark.parametrize(("kind", "circuit", "ids"), DECIMAL_PROFILE_GROUPS)
async def test_decimal_profile_reads_use_group_weekday_ids(
    kind: str, circuit: int | None, ids: tuple[str, ...]
) -> None:
    """Each decimal-profile group reads exactly its configured weekday IDs."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(version=DECIMAL_EVIDENCE["identity"]["firmware_version"]),
            controller(),
            *decimal_layout_probes(kind, circuit),
            values(ids),
        ]
    )
    snapshot = (
        await client.hot_water_schedule()
        if kind == "hot_water"
        else await client.heating_schedule(circuit=circuit or 1)
    )
    assert snapshot.complete
    assert tuple(day.parameter_id for day in snapshot.days) == ids
    assert client._request.await_args_list[-1].kwargs["params"] == {
        "Parameter": ",".join(ids)
    }


async def test_conflicting_decimal_weekday_cannot_leave_integer_write_eligible() -> (
    None
):
    """A later partial decimal JC probe must revoke the earlier integer match."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    partial_decimal = {
        HC[0]: {
            "name": FR_NAMES[0],
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
    }
    client._request = AsyncMock(
        side_effect=[
            device(version="adapter-version-not-used-for-selection"),
            controller(),
            structure(HC),
            partial_decimal,
            values(HC),
            {HC[0]: {"status": 1}},
        ]
    )

    with pytest.raises(BSBLANScheduleProbeError):
        await client.set_heating_schedule(
            ScheduleUpdate(monday=DaySchedule.from_bsblan_format("07:00-09:00"))
        )

    assert all(
        call.kwargs.get("base_path") != "/JS"
        for call in client._request.await_args_list
    )


@pytest.mark.parametrize(
    ("initial_permission", "alternate_permission"), [(0, 1), (1, 0)]
)
async def test_overlapping_jc_permission_denial_blocks_integer_write(
    initial_permission: int, alternate_permission: int
) -> None:
    """An explicit denial from either fresh JC observation must win."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    marker_response = {
        HC[1]: {
            "name": EVIDENCE["names"][1],
            "dataType": 9,
            "destination": 0,
            "readwrite": initial_permission,
            "error": 0,
        }
    }
    full_layout = structure(HC)
    full_layout[HC[1]]["readwrite"] = alternate_permission
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=0, version="any-adapter-version"),
            controller(),
            marker_response,
            full_layout,
            values(HC),
            {HC[1]: {"status": 1}},
        ]
    )
    update = ScheduleUpdate(tuesday=DaySchedule.from_bsblan_format("07:00-09:00"))

    with pytest.raises(BSBLANUnsupportedFeatureError):
        await client.set_heating_schedule(update)

    assert all(
        call.kwargs.get("base_path") != "/JS"
        for call in client._request.await_args_list
    )


@pytest.mark.parametrize(("kind", "circuit", "ids"), DECIMAL_PROFILE_GROUPS)
async def test_decimal_profile_writes_use_group_weekday_ids(
    kind: str, circuit: int | None, ids: tuple[str, ...]
) -> None:
    """Tuesday writes preserve decimal IDs and integer HC2 IDs exactly."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(version=DECIMAL_EVIDENCE["identity"]["firmware_version"]),
            controller(),
            *decimal_layout_probes(kind, circuit),
            values(ids),
            {ids[1]: {"status": 1}},
        ]
    )
    update = ScheduleUpdate(tuesday=DaySchedule.from_bsblan_format("06:00-08:00"))
    if kind == "hot_water":
        await client.set_hot_water_schedule(update)
    else:
        await client.set_heating_schedule(update, circuit=circuit or 1)
    write = client._request.await_args_list[-1]
    assert write.kwargs["data"]["Parameter"] == ids[1]
    assert write.kwargs["base_path"] == "/JS"


async def test_layout_invalidated_during_jq_does_not_enable_profile() -> None:
    """Recheck table status after values arrive before publishing a profile match."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    profile = standard()
    mapping = profile.mappings.heating[1]
    assert mapping is not None
    calls: list[dict[str, Any]] = []
    jc_reads = 0

    async def request(**kwargs: Any) -> dict[str, Any]:
        nonlocal jc_reads
        calls.append(kwargs)
        if kwargs.get("base_path") == "/JI":
            return device()
        if kwargs.get("params", {}).get("Parameter") == "6224,6225,6226":
            return controller()
        if kwargs.get("base_path", "").startswith("/JC="):
            jc_reads += 1
            if jc_reads == 1:
                return marker_probe("heating", 1, decimal=False)[1]
            return structure(HC) if jc_reads == 2 else {}
        if kwargs.get("params", {}).get("Parameter") == ",".join(HC):
            await client._schedules._profile_resolver._verify_table(
                profile,
                mapping,
                _TableProbeCache(),
                strict_incomplete_selection=False,
            )
            return values(HC)
        msg = "unexpected schedule request"
        raise AssertionError(msg)

    client._request = AsyncMock(side_effect=request)
    with pytest.raises(BSBLANScheduleProbeError, match="table_incomplete"):
        await client.heating_schedule()
    assert not client._schedules._validated_profiles
    assert all(call.get("base_path") != "/JS" for call in calls)


@pytest.mark.parametrize(("kind", "circuit", "ids"), DECIMAL_PROFILE_GROUPS)
@pytest.mark.parametrize(
    ("failure", "expected_error"),
    [
        ("layout_mismatch", BSBLANScheduleMappingError),
        ("layout_incomplete", BSBLANScheduleProbeError),
        ("value_incompatible", BSBLANScheduleMappingError),
    ],
)
async def test_decimal_profile_write_fails_closed_without_js(
    kind: str,
    circuit: int | None,
    ids: tuple[str, ...],
    failure: str,
    expected_error: type[Exception],
) -> None:
    """Bad or incomplete evidence never triggers a schedule write or fallback."""
    responses: list[dict[str, Any]] = [
        device(version=DECIMAL_EVIDENCE["identity"]["firmware_version"]),
        controller(),
    ]
    marker_probe_response, full_probe_response = decimal_layout_probes(kind, circuit)
    if failure == "layout_mismatch":
        full_probe_response[next(iter(full_probe_response))]["name"] = "Wrong weekday"
        responses.extend((marker_probe_response, full_probe_response))
    elif failure == "layout_incomplete":
        responses.append({})
    else:
        incompatible_values = values(ids)
        incompatible_values[ids[0]]["dataType"] = 0
        responses.extend(
            (marker_probe_response, full_probe_response, incompatible_values)
        )
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(side_effect=responses)
    update = ScheduleUpdate(tuesday=DaySchedule.from_bsblan_format("06:00-08:00"))

    operation = (
        client.set_hot_water_schedule(update)
        if kind == "hot_water"
        else client.set_heating_schedule(update, circuit=circuit or 1)
    )
    with pytest.raises(expected_error):
        await operation

    assert all(
        call.kwargs.get("base_path") != "/JS"
        for call in client._request.await_args_list
    )
    assert client._request.await_count == len(responses)


@pytest.mark.parametrize(
    ("device_change", "controller_change"),
    [
        ({"bus": "LPB"}, {}),
        ({"busdest": 1}, {}),
        ({}, {"family": "212"}),
        ({}, {"controller": "OTHER-CONTROLLER"}),
    ],
)
async def test_unverified_installation_never_probes_schedule_ids(
    device_change: dict[str, Any], controller_change: dict[str, str]
) -> None:
    """Table-based profiles still require the evidenced bus/controller scope."""
    client = BSBLAN(BSBLANConfig(host="example.com", schedule_default=False))
    client._request = AsyncMock(
        side_effect=[device(**device_change), controller(**controller_change)]
    )
    result = await client.discover_schedules()
    assert all(not a.enabled for a in result)
    assert client._request.await_count == 2


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "Wrong weekday"),
        ("dataType", 0),
        ("dataType", True),
        ("destination", 1),
        ("destination", False),
    ],
)
async def test_wrong_active_structure_is_not_enabled(field: str, value: Any) -> None:
    """Do not accept a wrong weekday label, type or destination under this profile."""
    raw = {
        **structure((HC[1],), (EVIDENCE["names"][1],)),
        **structure((HC_DECIMAL[1],), (FR_NAMES[1],), decimal=True),
    }
    raw[HC[1]][field] = value
    raw[HC_DECIMAL[1]][field] = value
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(side_effect=[device(), controller(), raw])
    with pytest.raises(BSBLANScheduleMappingError) as err:
        await client.heating_schedule()
    assert err.value.reason == "table_incompatible"
    assert client._request.await_count == 3


@pytest.mark.parametrize(
    "raw", [{}, {"501": {"name": "Monday"}}, {"501": {"error": 42}}]
)
async def test_incomplete_table_is_retryable_not_mapping_repair(raw: Any) -> None:
    """An incomplete static response is not evidence that weekday roles are wrong."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(side_effect=[device(), controller(), raw, {}])
    with pytest.raises(BSBLANScheduleProbeError, match="table_incomplete"):
        await client.heating_schedule()


@pytest.mark.parametrize("raw", [[], {HC[1]: None}, {HC_DECIMAL[1]: {"error": True}}])
async def test_malformed_table_keeps_response_classification(raw: Any) -> None:
    """Non-object structure envelopes/entities do not create mapping repairs."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(side_effect=[device(), controller(), raw])
    with pytest.raises(BSBLANMalformedResponseError):
        await client.heating_schedule()


async def test_structure_connection_failure_remains_retryable() -> None:
    """Network failures do not select a different profile or persist a mismatch."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(),
            controller(),
            BSBLANConnectionError(),
            device(),
            controller(),
            *integer_layout_probes("heating", 1),
            values(),
        ]
    )
    with pytest.raises(BSBLANConnectionError):
        await client.heating_schedule()
    assert (await client.heating_schedule()).complete


async def test_dhw_missing_does_not_disable_known_heating_groups() -> None:
    """A missing DHW definition does not invalidate compatible heating groups."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(),
            controller(),
            *integer_layout_probes("heating", 1),
            values(HC),
            *integer_layout_probes("heating", 2),
            values(HC2),
            {},
            {},
        ]
    )
    result = await client.discover_schedules()
    assert result[0].enabled
    assert result[1].enabled
    assert result[2].retry_required


async def test_explicit_table_assertion_cannot_be_silently_overridden() -> None:
    """Never override an explicit incompatible table assertion."""
    client = BSBLAN(BSBLANConfig(host="example.com", schedule_table="different-table"))
    client._request = AsyncMock(side_effect=[device(), controller()])
    result = await client.discover_schedules()
    assert all(not a.enabled for a in result)
    assert client._request.await_count == 2


async def test_ambiguous_signature_profiles_fail_closed_and_share_jc_probe() -> None:
    """Equivalent source scopes do not become safe just by choosing registry order."""
    other = standard().model_copy(update={"id": "another-source"})
    client = BSBLAN(
        BSBLANConfig(host="example.com", schedule_profiles=(standard(), other))
    )
    client._request = AsyncMock(side_effect=[device(), controller(), structure()])
    with pytest.raises(BSBLANScheduleMappingError) as err:
        await client.heating_schedule()
    assert err.value.reason == "profile_ambiguous"
    assert client._request.await_count == 3


@pytest.mark.parametrize("variant", ["duplicate", "blank"])
def test_declared_signature_cannot_duplicate_ids_or_use_blank_names(
    variant: str,
) -> None:
    """Reject incorrect certification data even when all other fields are valid."""
    data = standard().model_dump()
    signature = data["table_parameters"]
    data["table_parameters"] = (
        (*signature, signature[0])
        if variant == "duplicate"
        else ((signature[0][0], " "), *signature[1:])
    )
    with pytest.raises(ValidationError, match="exactly once"):
        ScheduleProfile.model_validate(data)


async def test_explicit_unsupported_structure_does_not_enable_a_profile() -> None:
    """An unsupported parameter is a complete incompatibility, not a match."""
    raw = {
        **structure((HC[1],), (EVIDENCE["names"][1],)),
        **structure((HC_DECIMAL[1],), (FR_NAMES[1],), decimal=True),
    }
    raw[HC[1]]["error"] = 7
    raw[HC_DECIMAL[1]]["error"] = 7
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(side_effect=[device(), controller(), raw])
    with pytest.raises(BSBLANScheduleMappingError, match="table_incompatible"):
        await client.heating_schedule()


async def test_layout_change_invalidates_cached_group_proofs() -> None:
    """An old successful table probe must not survive a changed active definition."""
    changed = structure()
    changed[HC[0]]["name"] = "Different weekday role"
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(),
            controller(),
            *integer_layout_probes("heating", 1),
            values(HC),
            *integer_layout_probes("heating", 2),
            values(HC2),
            *integer_layout_probes("hot_water", None),
            values(DHW),
            device(),
            controller(),
            changed,
            {},
            device(),
            controller(),
            changed,
            changed,
        ]
    )
    await client.discover_schedules()
    with pytest.raises(BSBLANScheduleProbeError, match="table_incomplete"):
        await client.set_heating_schedule(
            ScheduleUpdate(monday=DaySchedule.from_bsblan_format("07:00-09:00"))
        )
    with pytest.raises(BSBLANScheduleMappingError, match="table_incompatible"):
        await client.heating_schedule()
    assert client._request.await_count == 19
    assert all(
        c.kwargs.get("base_path") != "/JS" for c in client._request.await_args_list
    )


async def test_complete_table_match_wins_over_incomplete_alternate_layout() -> None:
    """A fully verified layout is usable when the alternate rows are absent."""
    original = standard()
    alternate = ScheduleProfile.model_validate(
        {
            **original.model_dump(),
            "id": "alternate",
            "table_parameters": tuple(
                (p, n + " alt") for p, n in original.table_parameters
            ),
        }
    )
    client = BSBLAN(
        BSBLANConfig(host="example.com", schedule_profiles=(original, alternate))
    )
    client._request = AsyncMock(
        side_effect=[device(), controller(), structure(), structure(), values()]
    )
    snapshot = await client.heating_schedule()
    assert snapshot.complete
    assert client._request.await_count == 5
