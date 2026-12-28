"""Regressions for schedule permissions, retries and local validation safety."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest

from bsblan import (
    BSBLAN,
    BSBLANConfig,
    BSBLANConnectionError,
    BSBLANError,
    BSBLANInvalidParameterError,
    BSBLANMalformedResponseError,
    BSBLANScheduleMappingError,
    BSBLANScheduleProbeError,
    BSBLANScheduleWriteError,
    BSBLANUnsupportedFeatureError,
    DaySchedule,
    Device,
    ScheduleMapping,
    ScheduleMappings,
    ScheduleUpdate,
)
from bsblan._schedules import _PermissionContext
from tests.test_schedule_profiles import (
    ALTERNATE_IDS,
    ALTERNATE_MAPPING,
    OVERLAP_IDS,
    OVERLAP_MAPPING,
    THIRD_IDS,
)
from tests.test_schedule_profiles import (
    DAYS as PROFILE_DAYS,
)
from tests.test_schedule_profiles import (
    IDS as PROFILE_IDS,
)
from tests.test_schedule_profiles import (
    MAPPING as PROFILE_MAPPING,
)
from tests.test_schedule_profiles import (
    controller_data as profile_controller_data,
)
from tests.test_schedule_profiles import (
    entity as profile_entity,
)
from tests.test_schedule_profiles import (
    profile as synthetic_profile,
)
from tests.test_standard_schedule_profiles import (
    HC,
    controller,
    device,
    marker_probe,
    structure,
    values,
)
from tests.test_unified_schedules import config as manual_config

DAY = DaySchedule.from_bsblan_format("07:00-09:00")
CHANGE = ScheduleUpdate(monday=DAY)


def value_response(permission: int | None) -> dict[str, Any]:
    """Keep the value probe compatible even when it does not carry permissions."""
    result = values()
    if permission is None:
        result[HC[0]].pop("readwrite")
    else:
        result[HC[0]]["readwrite"] = permission
    return result


@pytest.mark.parametrize("denial", [1, 2])
@pytest.mark.parametrize("value_permission", [None, 0])
async def test_layout_denial_wins_over_absent_or_allowing_value_permissions(
    denial: int,
    value_permission: int | None,
) -> None:
    """A fresh JC denial must survive a permission-less or contradictory JQ result."""
    layout = structure()
    layout[HC[0]]["readwrite"] = denial
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=1),
            controller(),
            marker_probe("heating", 1, decimal=False)[1],
            layout,
            value_response(value_permission),
            {HC[0]: {"status": 1}},
        ]
    )
    with pytest.raises(BSBLANUnsupportedFeatureError):
        await client.set_heating_schedule(CHANGE)
    assert client._request.await_count == 5
    assert all(
        c.kwargs.get("base_path") != "/JS" for c in client._request.await_args_list
    )


async def test_fresh_layout_allowance_avoids_redundant_permission_request() -> None:
    """Use current JC readwrite=0 when JQ omits flags under disabled defaults."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=0),
            controller(),
            marker_probe("heating", 1, decimal=False)[1],
            structure(),
            value_response(None),
            {HC[0]: {"status": 1}},
        ]
    )
    await client.set_heating_schedule(CHANGE)
    assert client._request.await_count == 6
    assert client._request.await_args_list[-1].kwargs["base_path"] == "/JS"


@pytest.mark.parametrize(
    ("expected_layout", "response", "expected_reason"),
    [
        (
            None,
            {"700": {"name": "Monday", "dataType": 9, "destination": 0}},
            "table_incomplete",
        ),
        (
            {},
            {"700": {"name": "Monday", "dataType": 9, "destination": 0}},
            "table_incomplete",
        ),
        (
            {"700": {"name": None, "destination": 0}},
            {"700": {"name": "Monday", "dataType": 9, "destination": 0}},
            "table_incomplete",
        ),
        (
            {"700": {"name": "Monday", "destination": 0}},
            {},
            "table_incomplete",
        ),
        (
            {"700": {"name": "Monday", "destination": 0}},
            {"700": {"name": "Tuesday", "dataType": 9, "destination": 0}},
            "table_incompatible",
        ),
    ],
)
async def test_permission_fallback_rejects_unverifiable_layouts(
    expected_layout: dict[str, Any] | None,
    response: dict[str, Any],
    expected_reason: str,
) -> None:
    """Malformed, incomplete and mismatched layout evidence cannot authorize writes."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(return_value=response)
    manager = client._schedules
    context = _PermissionContext(
        "heating", 1, automatic=True, expected_layout=expected_layout
    )

    key = manager._permission_key()

    with pytest.raises(BSBLANScheduleProbeError) as err:
        await manager._read_permission_structure(("700",), key, context)

    assert err.value.reason == expected_reason


async def test_malformed_permission_row_is_not_masked_by_prior_mismatch() -> None:
    """Malformed fallback data remains distinguishable from layout mismatch."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        return_value={
            "700": {
                "name": "Wrong",
                "dataType": 9,
                "destination": 0,
                "error": 0,
            },
            "710": None,
        }
    )
    manager = client._schedules
    expected_layout = {
        "700": {"name": "Monday", "destination": 0},
        "710": {"name": "Tuesday", "destination": 0},
    }
    context = _PermissionContext(
        "heating", 1, automatic=True, expected_layout=expected_layout
    )

    key = manager._permission_key()

    with pytest.raises(BSBLANMalformedResponseError):
        await manager._read_permission_structure(("700", "710"), key, context)


async def test_permission_fallback_validates_each_populated_layout_row() -> None:
    """All fresh rows must match before their explicit permissions are accepted."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    layout = {
        param: {
            "name": name,
            "dataType": 9,
            "destination": 0,
            "readwrite": 0,
            "error": 0,
        }
        for param, name in (("700", "Monday"), ("710", "Tuesday"))
    }
    client._request = AsyncMock(return_value=layout)
    manager = client._schedules
    expected_layout = {
        param: {"name": name, "destination": 0}
        for param, name in (("700", "Monday"), ("710", "Tuesday"))
    }
    context = _PermissionContext(
        "heating", 1, automatic=True, expected_layout=expected_layout
    )

    result = await manager._read_permission_structure(
        ("700", "710"), manager._permission_key(), context
    )

    assert result == {"700": True, "710": True}


async def test_empty_permission_fallback_does_not_send_a_request() -> None:
    """No populated parameters need an extra structure probe."""
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock()
    manager = client._schedules

    result = await manager._read_permission_structure(
        (),
        manager._permission_key(),
        _PermissionContext("heating", 1, automatic=True, expected_layout={}),
    )

    assert result == {}
    client._request.assert_not_awaited()


@pytest.mark.parametrize("fallback_kind", ["mismatch", "malformed-row", "non-object"])
async def test_permission_fallback_must_match_selected_schedule_layout(
    fallback_kind: str,
) -> None:
    """Rejected permission probes invalidate automatic trust before the next read."""
    identity = {
        **synthetic_profile().identity.model_dump(),
        "firmware_version": None,
    }
    integer_ids = ("9001", "9002", "9003.1", "9004", "9005", "9006", "9007")
    integer_names = (
        "integer-monday",
        "integer-tuesday",
        "integer-wednesday",
        "integer-thursday",
        "integer-friday",
        "integer-saturday",
        "integer-sunday",
    )
    decimal_ids = ("9301", "9003.1", "9303", "9304", "9305", "9306", "9307")
    decimal_names = (
        "decimal-monday",
        "decimal-tuesday",
        "decimal-wednesday",
        "decimal-thursday",
        "decimal-friday",
        "decimal-saturday",
        "decimal-sunday",
    )
    integer_mapping = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, integer_ids, strict=True))
    )
    decimal_mapping = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, decimal_ids, strict=True))
    )
    integer_profile = synthetic_profile(
        id="custom-integer",
        identity=identity,
        mappings=ScheduleMappings(heating={1: integer_mapping}),
        table_parameters=tuple(zip(integer_ids, integer_names, strict=True)),
    )
    decimal_profile = synthetic_profile(
        id="custom-decimal",
        identity=identity,
        mappings=ScheduleMappings(heating={1: decimal_mapping}),
        table_parameters=tuple(zip(decimal_ids, decimal_names, strict=True)),
    )
    marker_layout = {
        integer_ids[1]: {
            "name": integer_names[1],
            "dataType": 9,
            "destination": 0,
            "error": 0,
        },
        integer_ids[2]: {
            "name": integer_names[2],
            "dataType": 9,
            "destination": 0,
            "error": 0,
        },
    }
    integer_layout = {
        param: {
            "name": name,
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
        for param, name in zip(integer_ids, integer_names, strict=True)
    }
    conflicting_permission = {
        integer_ids[2]: {
            "name": decimal_names[1],
            "dataType": 9,
            "destination": 0,
            "readwrite": 0,
            "error": 0,
        }
    }
    expected_error: type[Exception] = BSBLANScheduleProbeError
    fallback_response: Any = conflicting_permission
    if fallback_kind == "malformed-row":
        fallback_response = {
            integer_ids[2]: {
                **integer_layout[integer_ids[2]],
                "readwrite": 0,
                "error": "invalid",
            }
        }
        expected_error = BSBLANMalformedResponseError
    elif fallback_kind == "non-object":
        fallback_response = [conflicting_permission]
        expected_error = BSBLANMalformedResponseError
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_profiles=(integer_profile, decimal_profile),
            schedule_table="synthetic-test-table",
        )
    )
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=0),
            profile_controller_data(),
            marker_layout,
            integer_layout,
            {param: profile_entity() for param in integer_ids},
            fallback_response,
            device(buswritable=0),
            profile_controller_data(),
            marker_layout,
            integer_layout,
            {param: profile_entity() for param in integer_ids},
        ]
    )
    update = ScheduleUpdate(wednesday=DAY)

    with pytest.raises(expected_error):
        await client.set_heating_schedule(update)

    assert client._request.await_count == 6
    assert client._schedules._validated_profiles == {}

    snapshot = await client.heating_schedule()

    assert snapshot.days[2].parameter_id == integer_ids[2]
    assert client._request.await_count == 11
    assert all(
        call.kwargs.get("base_path") != "/JS"
        for call in client._request.await_args_list
    )


async def test_same_profile_id_marker_change_blocks_schedule_write() -> None:
    """A shared custom profile ID cannot hide a changed decimal winner."""
    identity = {
        **synthetic_profile().identity.model_dump(),
        "firmware_version": None,
    }
    integer_ids = ("9001", "9002", "9003.1", "9004", "9005", "9006", "9007")
    integer_names = (
        "integer-monday",
        "integer-tuesday",
        "shared-decimal-marker",
        "integer-thursday",
        "integer-friday",
        "integer-saturday",
        "integer-sunday",
    )
    decimal_ids = ("9301", "9003.1", "9303", "9304", "9305", "9306", "9307")
    decimal_names = (
        "decimal-monday",
        "shared-decimal-marker",
        "decimal-wednesday",
        "decimal-thursday",
        "decimal-friday",
        "decimal-saturday",
        "decimal-sunday",
    )
    integer_mapping = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, integer_ids, strict=True))
    )
    decimal_mapping = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, decimal_ids, strict=True))
    )
    integer_profile = synthetic_profile(
        id="duplicate-wildcard-id",
        identity=identity,
        mappings=ScheduleMappings(heating={1: integer_mapping}),
        table_parameters=tuple(zip(integer_ids, integer_names, strict=True)),
    )
    decimal_profile = synthetic_profile(
        id="duplicate-wildcard-id",
        identity=identity,
        mappings=ScheduleMappings(heating={1: decimal_mapping}),
        table_parameters=tuple(zip(decimal_ids, decimal_names, strict=True)),
    )
    integer_layout = {
        param: {
            "name": name,
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
        for param, name in zip(integer_ids, integer_names, strict=True)
    }
    marker_response = {
        integer_ids[1]: integer_layout[integer_ids[1]],
    }
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_profiles=(integer_profile, decimal_profile),
            schedule_table="synthetic-test-table",
        )
    )
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=1),
            profile_controller_data(),
            marker_response,
            integer_layout,
            {param: profile_entity() for param in integer_ids},
            {integer_ids[0]: {"status": 1}},
        ]
    )

    with pytest.raises(BSBLANScheduleProbeError):
        await client.set_heating_schedule(CHANGE)

    assert all(
        call.kwargs.get("base_path") != "/JS"
        for call in client._request.await_args_list
    )


async def test_assertion_only_winner_keeps_alternate_layout_denials() -> None:
    """Permission denials from rejected candidates still apply to shared IDs."""
    exact_identity = synthetic_profile().identity.model_dump()
    wildcard_identity = {**exact_identity, "firmware_version": None}
    asserted = synthetic_profile(
        id="asserted-exact-profile",
        identity=exact_identity,
        mappings=ScheduleMappings(heating={1: PROFILE_MAPPING}),
        table_parameters=(),
    )
    alternate = synthetic_profile(
        id="wildcard-alternate",
        identity=wildcard_identity,
        mappings=ScheduleMappings(heating={1: OVERLAP_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in OVERLAP_IDS),
    )
    alternate_layout = {
        param: {
            "name": "wrong" if param == PROFILE_IDS[0] else "alternate",
            "dataType": 9,
            "destination": 0,
            "readwrite": 1 if param == PROFILE_IDS[0] else 0,
            "error": 0,
        }
        for param in OVERLAP_IDS
    }
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_profiles=(asserted, alternate),
            schedule_table="synthetic-test-table",
        )
    )
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=1, version="test-build"),
            profile_controller_data(),
            alternate_layout,
            {param: profile_entity(readwrite=0) for param in PROFILE_IDS},
            {PROFILE_IDS[0]: {"status": 1}},
        ]
    )

    with pytest.raises(BSBLANUnsupportedFeatureError):
        await client.set_heating_schedule(CHANGE)

    assert all(
        call.kwargs.get("base_path") != "/JS"
        for call in client._request.await_args_list
    )


async def test_assertion_only_profile_fails_closed_on_permission_fallback() -> None:
    """Rejected-profile rows cannot stand in for an assertion-only layout proof."""
    exact_identity = synthetic_profile().identity.model_dump()
    wildcard_identity = {**exact_identity, "firmware_version": None}
    asserted = synthetic_profile(
        id="asserted-exact-profile",
        identity=exact_identity,
        mappings=ScheduleMappings(heating={1: PROFILE_MAPPING}),
        table_parameters=(),
    )
    alternate = synthetic_profile(
        id="wildcard-alternate",
        identity=wildcard_identity,
        mappings=ScheduleMappings(heating={1: OVERLAP_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in OVERLAP_IDS),
    )
    alternate_layout = {
        param: {
            "name": "wrong" if param == PROFILE_IDS[0] else "alternate",
            "dataType": 9,
            "destination": 0,
            "readwrite": 0,
            "error": 0,
        }
        for param in OVERLAP_IDS
    }
    fallback = {
        PROFILE_IDS[0]: {
            "name": "wrong",
            "dataType": 9,
            "destination": 0,
            "readwrite": 0,
            "error": 0,
        }
    }
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_profiles=(asserted, alternate),
            schedule_table="synthetic-test-table",
        )
    )
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=0, version="test-build"),
            profile_controller_data(),
            alternate_layout,
            {param: profile_entity() for param in PROFILE_IDS},
            fallback,
            {PROFILE_IDS[0]: {"status": 1}},
        ]
    )
    with pytest.raises(BSBLANScheduleProbeError):
        await client.set_heating_schedule(CHANGE)
    assert all(
        call.kwargs.get("base_path") != "/JS"
        for call in client._request.await_args_list
    )


@pytest.mark.parametrize("first_wild_status", ["incompatible", "retry"])
async def test_mixed_registry_changed_shared_row_blocks_schedule_write(
    *, first_wild_status: str
) -> None:
    """Later partial rows cannot remove the retry blocker for an exact winner."""
    base_identity = synthetic_profile().identity.model_dump()
    wildcard_identity = {**base_identity, "firmware_version": None}
    exact_ids = ("8001", "8002", "8003", "8004", "8005", "8006", "8007")
    first_wild_ids = ("8101", "8102", "8300", "8104", "8105", "8106", "8107")
    second_wild_ids = ("8201", "8202", "8300", "8204", "8205", "8206", "8207")
    exact_names = tuple(f"exact-{day}" for day in PROFILE_DAYS)
    first_wild_names = (
        "first-monday",
        "first-tuesday",
        "shared-first",
        "first-thursday",
        "first-friday",
        "first-saturday",
        "first-sunday",
    )
    second_wild_names = (
        "second-monday",
        "second-tuesday",
        "shared-second",
        "second-thursday",
        "second-friday",
        "second-saturday",
        "second-sunday",
    )
    exact_mapping = ScheduleMapping(**dict(zip(PROFILE_DAYS, exact_ids, strict=True)))
    first_wild_mapping = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, first_wild_ids, strict=True))
    )
    second_wild_mapping = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, second_wild_ids, strict=True))
    )
    profiles = (
        synthetic_profile(
            id="exact-profile",
            identity=base_identity,
            mappings=ScheduleMappings(heating={1: exact_mapping}),
            table_parameters=tuple(zip(exact_ids, exact_names, strict=True)),
        ),
        synthetic_profile(
            id="first-wildcard",
            identity=wildcard_identity,
            mappings=ScheduleMappings(heating={1: first_wild_mapping}),
            table_parameters=tuple(zip(first_wild_ids, first_wild_names, strict=True)),
        ),
        synthetic_profile(
            id="second-wildcard",
            identity=wildcard_identity,
            mappings=ScheduleMappings(heating={1: second_wild_mapping}),
            table_parameters=tuple(
                zip(second_wild_ids, second_wild_names, strict=True)
            ),
        ),
    )

    def layout(
        ids: tuple[str, ...], names: tuple[str, ...], *, shared_name: str
    ) -> dict[str, Any]:
        result = {
            param: {
                "name": name,
                "dataType": 9,
                "destination": 0,
                "error": 0,
            }
            for param, name in zip(ids, names, strict=True)
        }
        if "8300" in result:
            result["8300"]["name"] = shared_name
        return result

    first_layout = layout(
        first_wild_ids,
        first_wild_names,
        shared_name=(
            "not-first" if first_wild_status == "incompatible" else "shared-first"
        ),
    )
    if first_wild_status == "retry":
        first_layout.pop(first_wild_ids[3])
    second_layout = layout(
        second_wild_ids,
        second_wild_names,
        shared_name=(
            "shared-first" if first_wild_status == "incompatible" else "shared-third"
        ),
    )
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_profiles=profiles,
            schedule_table="synthetic-test-table",
        )
    )
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=1, version="test-build"),
            profile_controller_data(),
            layout(exact_ids, exact_names, shared_name="exact-shared"),
            first_layout,
            second_layout,
            {param: profile_entity() for param in exact_ids},
            {exact_ids[0]: {"status": 1}},
        ]
    )

    with pytest.raises(BSBLANScheduleProbeError):
        await client.set_heating_schedule(CHANGE)

    assert all(
        call.kwargs.get("base_path") != "/JS"
        for call in client._request.await_args_list
    )


@pytest.mark.parametrize(
    "later_row",
    [
        "matching-decimal-marker",
        "malformed-error",
        "null-marker",
        "non-object-envelope",
    ],
)
async def test_later_group_probe_invalidates_cached_marker_selection(
    *, later_row: str
) -> None:
    """Fresh or malformed shared rows revoke cached wildcard layout decisions."""
    identity = {
        **synthetic_profile().identity.model_dump(),
        "firmware_version": None,
    }
    heating_ids = ("9001", "9002", "9004", "9005", "9006", "9007", "9008")
    heating_names = (
        "integer-monday",
        "integer-tuesday",
        "integer-wednesday",
        "integer-thursday",
        "integer-friday",
        "integer-saturday",
        "integer-sunday",
    )
    decimal_ids = ("9301", "9003.1", "9303", "9304", "9305", "9306", "9307")
    decimal_names = (
        "decimal-monday",
        "decimal-marker",
        "decimal-wednesday",
        "decimal-thursday",
        "decimal-friday",
        "decimal-saturday",
        "decimal-sunday",
    )
    water_ids = ("9003.1", "9401", "9402", "9403", "9404", "9405", "9406")
    water_names = (
        "decimal-marker",
        "water-tuesday",
        "water-wednesday",
        "water-thursday",
        "water-friday",
        "water-saturday",
        "water-sunday",
    )
    heating_mapping = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, heating_ids, strict=True))
    )
    decimal_mapping = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, decimal_ids, strict=True))
    )
    water_mapping = ScheduleMapping(**dict(zip(PROFILE_DAYS, water_ids, strict=True)))
    profiles = (
        synthetic_profile(
            id="cached-integer",
            identity=identity,
            mappings=ScheduleMappings(heating={1: heating_mapping}),
            table_parameters=tuple(zip(heating_ids, heating_names, strict=True)),
        ),
        synthetic_profile(
            id="cached-decimal",
            identity=identity,
            mappings=ScheduleMappings(heating={1: decimal_mapping}),
            table_parameters=tuple(zip(decimal_ids, decimal_names, strict=True)),
        ),
        synthetic_profile(
            id="later-water",
            identity=identity,
            mappings=ScheduleMappings(hot_water=water_mapping),
            table_parameters=tuple(zip(water_ids, water_names, strict=True)),
        ),
    )

    def layout(ids: tuple[str, ...], names: tuple[str, ...]) -> dict[str, Any]:
        return {
            param: {
                "name": name,
                "dataType": 9,
                "destination": 0,
                "error": 0,
            }
            for param, name in zip(ids, names, strict=True)
        }

    marker_response = {
        heating_ids[1]: {
            "name": heating_names[1],
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
    }
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_profiles=profiles,
            schedule_table="synthetic-test-table",
        )
    )
    water_layout = layout(water_ids, water_names)
    water_response: Any = water_layout
    if later_row == "malformed-error":
        water_layout[water_ids[0]]["error"] = "invalid"
    elif later_row == "null-marker":
        water_layout[water_ids[0]] = None
    elif later_row == "non-object-envelope":
        water_response = [water_layout]
    responses = [
        device(buswritable=1),
        profile_controller_data(),
        marker_response,
        layout(heating_ids, heating_names),
        {param: profile_entity() for param in heating_ids},
        device(buswritable=1),
        profile_controller_data(),
        water_response,
    ]
    if later_row != "matching-decimal-marker":
        responses.extend(
            [
                device(buswritable=1),
                profile_controller_data(),
                marker_response,
                layout(heating_ids, heating_names),
                {param: profile_entity() for param in heating_ids},
            ]
        )
    else:
        responses.extend(
            [
                {param: profile_entity() for param in water_ids},
                device(buswritable=1),
                profile_controller_data(),
                {
                    **marker_response,
                    decimal_ids[1]: {
                        "name": decimal_names[1],
                        "dataType": 9,
                        "destination": 0,
                        "error": 0,
                    },
                },
                layout(decimal_ids, decimal_names),
                {param: profile_entity() for param in decimal_ids},
            ]
        )
    client._request = AsyncMock(side_effect=responses)

    await client.heating_schedule()
    assert client._schedules._validated_profiles

    if later_row == "matching-decimal-marker":
        availability = await client.discover_schedules()
        assert availability[0].retry_required
        assert availability[0].reason == "discovery_invalidated"
        assert availability[2].enabled
        assert ("heating", 1) not in client._schedules._validated_profiles
        heating_snapshot = await client.heating_schedule()
        assert heating_snapshot.days[1].parameter_id == decimal_ids[1]
        assert client._request.await_count == 14
    else:
        with pytest.raises(BSBLANMalformedResponseError):
            await client.hot_water_schedule()
        snapshot = await client.heating_schedule()
        assert snapshot.days[0].parameter_id == heating_ids[0]
        assert client._request.await_count == 13


async def test_dhw_recovery_does_not_clear_cached_heating_discovery() -> None:
    """A later DHW table recovery leaves independent HC1/HC2 results usable."""
    identity = synthetic_profile().identity.model_dump()
    hc1 = synthetic_profile(
        id="cached-hc1",
        identity=identity,
        mappings=ScheduleMappings(heating={1: PROFILE_MAPPING}),
        table_parameters=tuple((param, "hc1") for param in PROFILE_IDS),
    )
    hc2 = synthetic_profile(
        id="cached-hc2",
        identity=identity,
        mappings=ScheduleMappings(heating={2: ALTERNATE_MAPPING}),
        table_parameters=tuple((param, "hc2") for param in ALTERNATE_IDS),
    )
    dhw = synthetic_profile(
        id="cached-dhw",
        identity=identity,
        mappings=ScheduleMappings(
            hot_water=ScheduleMapping(**dict(zip(PROFILE_DAYS, THIRD_IDS, strict=True)))
        ),
        table_parameters=tuple((param, "dhw") for param in THIRD_IDS),
    )

    def layout(ids: tuple[str, ...], name: str) -> dict[str, Any]:
        return {
            param: {
                "name": name,
                "dataType": 9,
                "destination": 0,
                "error": 0,
            }
            for param in ids
        }

    incomplete_dhw = layout(THIRD_IDS, "dhw")
    incomplete_dhw.pop(THIRD_IDS[0])
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_profiles=(hc1, hc2, dhw),
            schedule_table="synthetic-test-table",
        )
    )
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=1, version="test-build"),
            profile_controller_data(),
            layout(PROFILE_IDS, "hc1"),
            {param: profile_entity() for param in PROFILE_IDS},
            layout(ALTERNATE_IDS, "hc2"),
            {param: profile_entity() for param in ALTERNATE_IDS},
            incomplete_dhw,
            device(buswritable=1, version="test-build"),
            profile_controller_data(),
            layout(THIRD_IDS, "dhw"),
            {param: profile_entity() for param in THIRD_IDS},
        ]
    )

    first = await client.discover_schedules(refresh=True)
    second = await client.discover_schedules()

    assert first[0].enabled
    assert first[1].enabled
    assert first[2].retry_required
    assert all(result.enabled for result in second)


async def test_cached_discovery_does_not_cache_layout_write_permissions() -> None:
    """A later write must honor a newly observed denial, not a prior read's allow."""
    denied = structure()
    denied[HC[0]]["readwrite"] = 1
    client = BSBLAN(BSBLANConfig(host="example.com"))
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=1),
            controller(),
            marker_probe("heating", 1, decimal=False)[1],
            structure(),
            values(),
            device(buswritable=1),
            controller(),
            marker_probe("heating", 1, decimal=False)[1],
            denied,
            value_response(None),
            {HC[0]: {"status": 1}},
        ]
    )
    await client.heating_schedule()
    with pytest.raises(BSBLANUnsupportedFeatureError):
        await client.set_heating_schedule(CHANGE)
    assert client._request.await_count == 10


@pytest.mark.parametrize(
    ("bad_update", "error"),
    [
        (None, BSBLANInvalidParameterError),
        ("raw", BSBLANInvalidParameterError),
        (ScheduleUpdate(), BSBLANInvalidParameterError),
        (ScheduleUpdate(monday=DaySchedule()), BSBLANUnsupportedFeatureError),
    ],
)
@pytest.mark.parametrize("automatic", [True, False])
async def test_invalid_update_is_rejected_before_resolution_io(
    bad_update: Any,
    error: type[Exception],
    *,
    automatic: bool,
) -> None:
    """Local input failures must not depend on device connectivity or mappings."""
    config = BSBLANConfig(host="example.com")
    if not automatic:
        config.schedule_profiles = ()
    client = BSBLAN(config)
    client._request = AsyncMock(side_effect=BSBLANConnectionError("must not request"))
    with pytest.raises(error):
        await client.set_heating_schedule(bad_update)
    client._request.assert_not_awaited()


def reply(body: dict[str, Any]) -> Any:
    """Build a fake HTTP context; transport retries still execute for real."""
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.read = AsyncMock(return_value=json.dumps(body).encode())
    context = MagicMock()
    context.__aenter__.return_value = response
    return context


@pytest.mark.parametrize("field", ["host", "port", "passkey"])
async def test_single_day_retry_cannot_follow_a_changed_transport_target(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    """Even a successful second response cannot authorize a retargeted retry."""
    async with aiohttp.ClientSession() as session:
        client = BSBLAN(manual_config(), session=session)
        client._device = Device(**device(buswritable=1))
        request = Mock(
            side_effect=[
                aiohttp.ClientConnectionError("transient"),
                reply({"700": {"status": 1}}),
            ]
        )
        session.request = request

        async def backoff(_delay: float) -> None:
            setattr(
                client.config,
                field,
                {"host": "other.example", "port": 8081, "passkey": "changed"}[field],
            )

        monkeypatch.setattr("backoff._async.asyncio.sleep", backoff)
        with pytest.raises(BSBLANScheduleWriteError) as err:
            await client.set_heating_schedule(CHANGE)
        assert request.call_count == 1
        assert isinstance(err.value.__cause__, BSBLANScheduleMappingError)
        assert err.value.acknowledged_days == ()
        assert err.value.failed_day == "monday"
        # A failed guarded write must not constrain an unrelated later read.
        await client._request(params={"Parameter": "700"})
        assert request.call_count == 2


@pytest.mark.parametrize(
    "change", ["metadata", "generation", "permission", "unchanged"]
)
async def test_automatic_retry_rechecks_current_mapping_and_permission_proof(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Retry backoff cannot keep using revoked automatic preflight evidence."""
    async with aiohttp.ClientSession() as session:
        client = BSBLAN(BSBLANConfig(host="example.com"), session=session)
        writes = []

        def dispatch(_method: str, url: Any, **kwargs: Any) -> Any:
            if url.path == "/JI":
                return reply(device(buswritable=1))
            if url.path.startswith("/JC="):
                return reply(structure())
            if url.path == "/JQ":
                return reply(
                    controller()
                    if kwargs["params"]["Parameter"] == "6224,6225,6226"
                    else values()
                )
            writes.append(str(url))
            if len(writes) == 1:
                message = "transient"
                raise aiohttp.ClientConnectionError(message)
            return reply({HC[0]: {"status": 1}})

        session.request = Mock(side_effect=dispatch)

        async def backoff(_delay: float) -> None:
            if change == "metadata":
                client._device.busdest = 99
            elif change == "generation":
                client.invalidate_schedule_profiles()
            elif change == "permission":
                client._device.buswritable = 0

        monkeypatch.setattr("backoff._async.asyncio.sleep", backoff)
        if change == "unchanged":
            await client.set_heating_schedule(CHANGE)
            assert len(writes) == 2
            return
        with pytest.raises(BSBLANScheduleWriteError) as err:
            await client.set_heating_schedule(CHANGE)
        expected = {
            "metadata": BSBLANScheduleMappingError,
            "generation": BSBLANScheduleProbeError,
            "permission": BSBLANUnsupportedFeatureError,
        }[change]
        assert isinstance(err.value.__cause__, expected)
        assert len(writes) == 1


@pytest.mark.parametrize("response_case", ["changed", "malformed"])
async def test_overlapping_jc_conflict_blocks_shared_id_write_retry(
    monkeypatch: pytest.MonkeyPatch,
    response_case: str,
) -> None:
    """New JC evidence on overlapping IDs revokes a stale write, even if malformed."""
    overlap_ids = (PROFILE_IDS[0], *ALTERNATE_IDS[1:])
    overlap_mapping = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, overlap_ids, strict=True))
    )
    exact_hc1 = synthetic_profile(
        id="exact-hc1",
        mappings=ScheduleMappings(heating={1: PROFILE_MAPPING}),
        table_parameters=tuple((param, "test") for param in PROFILE_IDS),
    )
    wildcard_hc2 = synthetic_profile(
        id="wildcard-hc2",
        identity={
            **synthetic_profile().identity.model_dump(),
            "firmware_version": None,
        },
        mappings=ScheduleMappings(heating={2: overlap_mapping}),
        table_parameters=tuple((param, "alternate") for param in overlap_ids),
    )
    config = BSBLANConfig(
        host="example.com",
        schedule_profiles=(exact_hc1, wildcard_hc2),
        schedule_table="synthetic-test-table",
    )
    async with aiohttp.ClientSession() as session:
        client = BSBLAN(config, session=session)
        table_reads = 0
        writes: list[str] = []

        def dispatch(_method: str, url: Any, **kwargs: Any) -> Any:
            nonlocal table_reads
            if url.path == "/JI":
                return reply(device(buswritable=1, version="test-build"))
            if url.path.startswith("/JC="):
                table_reads += 1
                params = tuple(url.path.split("=", 1)[1].split(","))
                if table_reads == 1:
                    return reply(
                        {
                            param: {
                                "name": "test",
                                "dataType": 9,
                                "destination": 0,
                                "readwrite": 0,
                                "error": 0,
                            }
                            for param in params
                        }
                    )
                response = {
                    param: {
                        "name": "third layout"
                        if param == PROFILE_IDS[0]
                        else "alternate",
                        "dataType": 9,
                        "destination": 0,
                        "readwrite": 0,
                        "error": 0,
                    }
                    for param in params
                }
                if response_case == "malformed":
                    response[params[-1]] = None
                return reply(response)
            if url.path == "/JQ":
                return reply(
                    profile_controller_data()
                    if kwargs["params"]["Parameter"] == "6224,6225,6226"
                    else {param: profile_entity(readwrite=0) for param in PROFILE_IDS}
                )
            writes.append(str(url))
            if len(writes) == 1:
                message = "transient"
                raise aiohttp.ClientConnectionError(message)
            return reply({PROFILE_IDS[0]: {"status": 1}})

        session.request = Mock(side_effect=dispatch)

        async def backoff(_delay: float) -> None:
            with suppress(
                BSBLANMalformedResponseError,
                BSBLANScheduleMappingError,
                BSBLANScheduleProbeError,
            ):
                await client._schedules._resolve("heating", 2, refresh=True)

        monkeypatch.setattr("backoff._async.asyncio.sleep", backoff)
        with pytest.raises(BSBLANScheduleWriteError):
            await client.set_heating_schedule(CHANGE)
        assert table_reads == 2
        assert len(writes) == 1


async def test_mixed_overlap_conflict_and_malformed_row_blocks_write_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed and conflicting rows together still revoke exact profile proofs."""
    ids_b = (PROFILE_IDS[0], PROFILE_IDS[1], *ALTERNATE_IDS[2:])
    ids_c = (PROFILE_IDS[0], PROFILE_IDS[1], *THIRD_IDS[2:])
    mapping_b = ScheduleMapping(**dict(zip(PROFILE_DAYS, ids_b, strict=True)))
    mapping_c = ScheduleMapping(**dict(zip(PROFILE_DAYS, ids_c, strict=True)))
    base = synthetic_profile(
        id="asserted-base",
        mappings=ScheduleMappings(heating={1: PROFILE_MAPPING}),
    )
    alternate_b = synthetic_profile(
        id="alternate-b",
        mappings=ScheduleMappings(heating={1: mapping_b}),
        table_parameters=tuple((param, "layout-b") for param in ids_b),
    )
    alternate_c = synthetic_profile(
        id="alternate-c",
        mappings=ScheduleMappings(heating={1: mapping_c}),
        table_parameters=tuple((param, "layout-c") for param in ids_c),
    )
    config = BSBLANConfig(
        host="example.com",
        schedule_profiles=(base, alternate_b, alternate_c),
        schedule_table="synthetic-test-table",
    )
    async with aiohttp.ClientSession() as session:
        client = BSBLAN(config, session=session)
        changed_probes = 0
        writes: list[str] = []

        def layout(ids: tuple[str, ...], name: str) -> dict[str, Any]:
            return {
                param: {
                    "name": name,
                    "dataType": 9,
                    "destination": 0,
                    "error": 0,
                }
                for param in ids
            }

        def dispatch(_method: str, url: Any, **kwargs: Any) -> Any:
            nonlocal changed_probes
            if url.path == "/JI":
                return reply(device(buswritable=1, version="test-build"))
            if url.path.startswith("/JC="):
                params = tuple(url.path.split("=", 1)[1].split(","))
                if params == ids_b:
                    return reply(layout(ids_b, "wrong"))
                if params == ids_c:
                    changed_probes += 1
                    if changed_probes == 1:
                        return reply(layout(ids_c, "wrong"))
                    partial = layout(ids_c, "layout-c")
                    partial[PROFILE_IDS[0]]["name"] = "wrong"
                    partial[PROFILE_IDS[1]] = None
                    return reply(partial)
                msg = "unexpected JC parameter tuple"
                raise AssertionError(msg)
            if url.path == "/JQ":
                return reply(
                    profile_controller_data()
                    if kwargs["params"]["Parameter"] == "6224,6225,6226"
                    else {param: profile_entity(readwrite=0) for param in PROFILE_IDS}
                )
            writes.append(str(url))
            if len(writes) == 1:
                message = "transient"
                raise aiohttp.ClientConnectionError(message)
            return reply({PROFILE_IDS[0]: {"status": 1}})

        session.request = Mock(side_effect=dispatch)

        async def backoff(_delay: float) -> None:
            with suppress(
                BSBLANMalformedResponseError,
                BSBLANScheduleMappingError,
                BSBLANScheduleProbeError,
            ):
                await client._schedules._resolve("heating", 1, refresh=True)

        monkeypatch.setattr("backoff._async.asyncio.sleep", backoff)
        with pytest.raises(BSBLANScheduleWriteError):
            await client.set_heating_schedule(CHANGE)
        assert changed_probes == 2
        assert len(writes) == 1


async def test_exact_profile_retry_transition_blocks_inflight_write_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Newly incomplete exact-profile evidence revokes an in-flight write proof."""
    exact_profile = synthetic_profile(
        mappings=ScheduleMappings(heating={1: PROFILE_MAPPING, 2: PROFILE_MAPPING})
    )
    alternate_profile = synthetic_profile(
        id="alternate-layout",
        identity={
            **synthetic_profile().identity.model_dump(),
            "firmware_version": None,
        },
        mappings=ScheduleMappings(heating={1: ALTERNATE_MAPPING, 2: ALTERNATE_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in ALTERNATE_IDS),
    )
    client_config = BSBLANConfig(
        host="example.com",
        schedule_profiles=(exact_profile, alternate_profile),
        schedule_table="synthetic-test-table",
    )
    async with aiohttp.ClientSession() as session:
        client = BSBLAN(client_config, session=session)
        alternate_probes = 0
        writes: list[str] = []

        def dispatch(_method: str, url: Any, **kwargs: Any) -> Any:
            nonlocal alternate_probes
            if url.path == "/JI":
                return reply(device(buswritable=1, version="test-build"))
            if url.path.startswith("/JC="):
                alternate_probes += 1
                if alternate_probes < 3:
                    return reply(
                        {
                            param: {
                                "name": "wrong label",
                                "dataType": 9,
                                "destination": 0,
                                "error": 0,
                            }
                            for param in ALTERNATE_IDS
                        }
                    )
                return reply(
                    {
                        ALTERNATE_IDS[0]: {
                            "name": "alternate",
                            "dataType": 9,
                            "destination": 0,
                            "error": 0,
                        }
                    }
                )
            if url.path == "/JQ":
                return reply(
                    profile_controller_data()
                    if kwargs["params"]["Parameter"] == "6224,6225,6226"
                    else {param: profile_entity(readwrite=0) for param in PROFILE_IDS}
                )
            writes.append(str(url))
            if len(writes) == 1:
                message = "transient"
                raise aiohttp.ClientConnectionError(message)
            return reply({PROFILE_IDS[0]: {"status": 1}})

        session.request = Mock(side_effect=dispatch)

        async def backoff(_delay: float) -> None:
            with suppress(BSBLANScheduleProbeError):
                await client._schedules._resolve("heating", 1, refresh=True)

        monkeypatch.setattr("backoff._async.asyncio.sleep", backoff)
        availability = await client.discover_schedules()
        assert availability[0].enabled
        assert availability[1].enabled
        with pytest.raises(BSBLANScheduleWriteError) as err:
            await client.set_heating_schedule(CHANGE)
        assert isinstance(err.value.__cause__, BSBLANScheduleProbeError)
        assert alternate_probes == 3
        assert len(writes) == 1


async def test_shared_layout_change_invalidates_write_retry_across_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A different group's changed layout revokes a shared-ID write proof."""
    exact_hc1 = synthetic_profile(
        id="exact-hc1",
        mappings=ScheduleMappings(heating={1: PROFILE_MAPPING}),
        table_parameters=tuple((param, "test") for param in PROFILE_IDS),
    )
    wildcard_hc2 = synthetic_profile(
        id="wildcard-hc2",
        identity={
            **synthetic_profile().identity.model_dump(),
            "firmware_version": None,
        },
        mappings=ScheduleMappings(heating={2: PROFILE_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in PROFILE_IDS),
    )
    config = BSBLANConfig(
        host="example.com",
        schedule_profiles=(exact_hc1, wildcard_hc2),
        schedule_table="synthetic-test-table",
    )
    async with aiohttp.ClientSession() as session:
        client = BSBLAN(config, session=session)
        table_reads = 0
        writes: list[str] = []

        def dispatch(_method: str, url: Any, **kwargs: Any) -> Any:
            nonlocal table_reads
            if url.path == "/JI":
                return reply(device(buswritable=1, version="test-build"))
            if url.path.startswith("/JC="):
                table_reads += 1
                name = "test" if table_reads == 1 else "third layout"
                return reply(
                    {
                        param: {
                            "name": name,
                            "dataType": 9,
                            "destination": 0,
                            "readwrite": 0,
                            "error": 0,
                        }
                        for param in PROFILE_IDS
                    }
                )
            if url.path == "/JQ":
                return reply(
                    profile_controller_data()
                    if kwargs["params"]["Parameter"] == "6224,6225,6226"
                    else {param: profile_entity(readwrite=0) for param in PROFILE_IDS}
                )
            writes.append(str(url))
            if len(writes) == 1:
                message = "transient"
                raise aiohttp.ClientConnectionError(message)
            return reply({PROFILE_IDS[0]: {"status": 1}})

        session.request = Mock(side_effect=dispatch)

        async def backoff(_delay: float) -> None:
            with suppress(BSBLANScheduleMappingError, BSBLANScheduleProbeError):
                await client._schedules._resolve("heating", 2, refresh=True)

        monkeypatch.setattr("backoff._async.asyncio.sleep", backoff)
        with pytest.raises(BSBLANScheduleWriteError) as err:
            await client.set_heating_schedule(CHANGE)
        assert isinstance(err.value.__cause__, BSBLANScheduleProbeError)
        assert table_reads == 2
        assert len(writes) == 1


@pytest.mark.parametrize("invalidate_profile_cache", [False, True])
async def test_unchanged_target_still_allows_normal_bounded_retry(
    monkeypatch: pytest.MonkeyPatch,
    *,
    invalidate_profile_cache: bool,
) -> None:
    """Adding retry guards must not disable legitimate transport retries."""
    async with aiohttp.ClientSession() as session:
        client = BSBLAN(manual_config(), session=session)
        client._device = Device(**device(buswritable=1))
        request = Mock(
            side_effect=[
                aiohttp.ClientConnectionError("transient"),
                reply({"700": {"status": 1}}),
            ]
        )
        session.request = request

        async def backoff(_delay: float) -> None:
            if invalidate_profile_cache:
                client.invalidate_schedule_profiles()

        monkeypatch.setattr("backoff._async.asyncio.sleep", backoff)
        await client.set_heating_schedule(CHANGE)
        assert request.call_count == 2
        assert request.call_args_list[0].args[1] == request.call_args_list[1].args[1]


async def test_attempt_guard_is_task_local_and_resets_after_exit() -> None:
    """A blocked protected request must not leak its guard into another task."""
    async with aiohttp.ClientSession() as session:
        client = BSBLAN(manual_config(), session=session)
        session.request = Mock(side_effect=[reply({}), reply({})])
        start = asyncio.Event()

        async def unprotected_read() -> dict[str, Any]:
            await start.wait()
            return await client._request()

        reader = asyncio.create_task(unprotected_read())
        guard = Mock(side_effect=BSBLANError("blocked"))
        with client._transport.guard_attempts(guard):
            start.set()
            assert await reader == {}
            with pytest.raises(BSBLANError, match="blocked"):
                await client._request()
        assert await client._request() == {}
        assert session.request.call_count == 2
        guard.assert_called_once_with()


async def test_attempt_guard_is_isolated_between_client_instances() -> None:
    """A nested request on another transport must not inherit this client's proof."""
    async with aiohttp.ClientSession() as session:
        first = BSBLAN(manual_config(), session=session)
        other = BSBLAN(manual_config(), session=session)
        session.request = Mock(return_value=reply({}))
        guard = Mock(side_effect=BSBLANError("blocked"))
        with first._transport.guard_attempts(guard):
            assert await other._request() == {}
        guard.assert_not_called()


async def test_cancelled_write_resets_guard_before_followup_read() -> None:
    """Cancellation unwinds the attempt scope before the same task continues."""
    async with aiohttp.ClientSession() as session:
        client = BSBLAN(manual_config(), session=session)
        client._device = Device(**device(buswritable=1))
        started = asyncio.Event()
        never = asyncio.Event()
        pending = MagicMock()

        async def enter() -> Any:
            started.set()
            await never.wait()
            return MagicMock()

        pending.__aenter__.side_effect = enter
        session.request = Mock(side_effect=[pending, reply({})])

        async def worker() -> dict[str, Any]:
            try:
                await client.set_heating_schedule(CHANGE)
            except asyncio.CancelledError:
                client.config.host = "other.example"
                return await client._request()
            message = "Write unexpectedly completed"
            raise AssertionError(message)

        task = asyncio.create_task(worker())
        await started.wait()
        task.cancel()
        assert await task == {}
        assert session.request.call_count == 2


@pytest.mark.parametrize(
    "contradiction", ["renamed-row", "non-object-envelope", "unreadable-body"]
)
async def test_manual_permission_probe_revokes_cached_automatic_mapping(
    contradiction: str,
) -> None:
    """A permission /JC for one group also invalidates other groups' evidence."""
    hc1 = synthetic_profile(
        id="cached-hc1",
        mappings=ScheduleMappings(heating={1: PROFILE_MAPPING}),
        table_parameters=tuple((param, "hc1") for param in PROFILE_IDS),
    )
    manual_hc2 = ScheduleMapping(
        **dict(zip(PROFILE_DAYS, (PROFILE_IDS[0], *ALTERNATE_IDS[1:]), strict=True))
    )
    layout = {
        param: {"name": "hc1", "dataType": 9, "destination": 0, "error": 0}
        for param in PROFILE_IDS
    }
    renamed: Any = {
        PROFILE_IDS[0]: {**layout[PROFILE_IDS[0]], "name": "other", "readwrite": 0}
    }
    probe = [device(buswritable=0, version="test-build"), profile_controller_data()]
    values_ = {param: profile_entity() for param in PROFILE_IDS}
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_profiles=(hc1,),
            schedule_table="synthetic-test-table",
            schedule_mappings=ScheduleMappings(heating={2: manual_hc2}),
        )
    )
    client._request = AsyncMock(
        side_effect=[
            *probe,
            layout,
            values_,
            {
                "renamed-row": renamed,
                "non-object-envelope": [renamed],
                "unreadable-body": BSBLANMalformedResponseError("bad body"),
            }[contradiction],
            *(
                [{PROFILE_IDS[0]: {"status": 1}}]
                if contradiction == "renamed-row"
                else []
            ),
            *probe,
            layout,
            values_,
        ]
    )
    await client.heating_schedule()

    if contradiction == "renamed-row":
        await client.set_heating_schedule(CHANGE, circuit=2)
    else:
        with pytest.raises(BSBLANMalformedResponseError):
            await client.set_heating_schedule(CHANGE, circuit=2)
    before = client._request.await_count
    await client.heating_schedule()

    assert client._request.await_count == before + 4


async def test_matching_permission_probe_still_allows_automatic_write() -> None:
    """Observing consistent fallback rows must not block a legitimate write."""
    hc1 = synthetic_profile(
        id="writable-hc1",
        mappings=ScheduleMappings(heating={1: PROFILE_MAPPING}),
        table_parameters=tuple((param, "hc1") for param in PROFILE_IDS),
    )
    layout = {
        param: {"name": "hc1", "dataType": 9, "destination": 0, "error": 0}
        for param in PROFILE_IDS
    }
    client = BSBLAN(
        BSBLANConfig(
            host="example.com",
            schedule_profiles=(hc1,),
            schedule_table="synthetic-test-table",
        )
    )
    client._request = AsyncMock(
        side_effect=[
            device(buswritable=0, version="test-build"),
            profile_controller_data(),
            layout,
            {param: profile_entity() for param in PROFILE_IDS},
            {PROFILE_IDS[0]: {**layout[PROFILE_IDS[0]], "readwrite": 0}},
            {PROFILE_IDS[0]: {"status": 1}},
        ]
    )

    await client.set_heating_schedule(CHANGE)

    assert client._request.await_args_list[-1].kwargs["base_path"] == "/JS"
