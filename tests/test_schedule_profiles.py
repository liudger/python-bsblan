"""Synthetic profile evidence is not a certified real-device weekday mapping."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from bsblan import Device, ScheduleAvailability, ScheduleMapping, ScheduleMappings
from bsblan import schedule_profiles as profiles
from bsblan._schedule_profiles import (
    ScheduleProfileResolver,
    _MarkerCandidateState,
    _MarkerSelection,
    _prior_table_status,
    _ProfileCandidateState,
    _ScheduleResolution,
    _TableProbeCache,
)
from bsblan.exceptions import BSBLANConnectionError, BSBLANMalformedResponseError

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
IDS = ("9001", "9002", "9003", "9004", "9005", "9006", "9007")
ALTERNATE_IDS = ("9101", "9102", "9103", "9104", "9105", "9106", "9107")
OVERLAP_IDS = (IDS[0], *ALTERNATE_IDS[1:])
THIRD_IDS = ("9201", "9202", "9203", "9204", "9205", "9206", "9207")
MAPPING = ScheduleMapping(**dict(zip(DAYS, IDS, strict=True)))
ALTERNATE_MAPPING = ScheduleMapping(**dict(zip(DAYS, ALTERNATE_IDS, strict=True)))
OVERLAP_MAPPING = ScheduleMapping(**dict(zip(DAYS, OVERLAP_IDS, strict=True)))
THIRD_MAPPING = ScheduleMapping(**dict(zip(DAYS, THIRD_IDS, strict=True)))
IDENTITY = {
    "firmware_version": "test-build",
    "bus": "BSB",
    "destination": 0,
    "controller": "TEST-CONTROLLER",
    "family": 211,
    "variant": 127,
    "table": "synthetic-test-table",
}


def entity(value: Any = "06:00-08:00", **changes: Any) -> dict[str, Any]:
    """Build raw API data without claiming live-device evidence."""
    return {
        "name": "test",
        "unit": "",
        "desc": "",
        "error": 0,
        "dataType": 9,
        "value": value,
        **changes,
    }


def profile(**changes: Any) -> profiles.ScheduleProfile:
    """Describe a deliberately synthetic deployment profile."""
    return profiles.ScheduleProfile(
        **{
            "id": "synthetic",
            "evidence": "Synthetic unit test only; not controller evidence",
            "identity": IDENTITY,
            "mappings": ScheduleMappings(heating={1: MAPPING}, hot_water=MAPPING),
            **changes,
        }
    )


def controller_data() -> dict[str, Any]:
    """Return raw controller identity, distinct from adapter firmware."""
    return {
        "6224": entity("TEST-CONTROLLER", dataType=7),
        "6225": entity("211", dataType=0),
        "6226": entity("127", dataType=0),
    }


def probe_data() -> dict[str, Any]:
    """Return all seven candidate parameters."""
    return {param: entity() for param in IDS}


def resolver(
    *,
    registry: tuple[profiles.ScheduleProfile, ...] | None = None,
    table: str | None = "synthetic-test-table",
    identity: dict[str, Any] | None = None,
    probe: Any = None,
    device_changes: dict[str, Any] | None = None,
) -> tuple[ScheduleProfileResolver, AsyncMock, AsyncMock]:
    """Keep the tests at the resolver's request boundary."""
    device = AsyncMock(
        return_value=Device(
            name="Test",
            version="test-build",
            MAC="test",
            uptime=0,
            bus="BSB",
            busdest=0,
        ).model_copy(update=device_changes or {})
    )
    request = AsyncMock(
        side_effect=[
            controller_data() if identity is None else identity,
            probe_data() if probe is None else probe,
        ]
    )
    return (
        ScheduleProfileResolver(
            request=request,
            device=device,
            profiles=(profile(),) if registry is None else registry,
            table=table,
        ),
        request,
        device,
    )


def test_omitted_row_revokes_a_prior_incompatible_table_conclusion() -> None:
    """An omitted overlapping row makes the old mismatch inconclusive."""
    status = _prior_table_status(
        {},
        (("9002", "Tuesday"), ("9003", "Wednesday")),
        0,
        ("9002",),
        "incompatible",
    )

    assert status == "retry"


def test_active_malformed_marker_invalidates_batch_trust() -> None:
    """Malformed in-batch marker rows clear status and advance proof revision."""
    subject, _, _ = resolver()
    selected_signature = ((("9001", "Monday"), ("9002", "Tuesday")), 0)
    alternate_signature = ((("9301", "Monday"), ("9302.1", "Tuesday")), 0)
    candidates = (
        _MarkerCandidateState("integer", selected_signature, "9002", "Tuesday"),
        _MarkerCandidateState("decimal", alternate_signature, "9302.1", "Tuesday"),
    )
    selection = _MarkerSelection("integer", selected_signature, candidates)
    subject._table_statuses[selected_signature] = ("match", True)
    subject._table_revision = 4
    subject._latest_table_rows[("9002", 0)] = {
        "name": "Tuesday",
        "dataType": 9,
        "destination": 0,
        "error": 0,
    }
    subject._latest_table_rows[("9302.1", 0)] = None
    tables = _TableProbeCache(marker_selections={("heating", 1): selection})

    with pytest.raises(BSBLANMalformedResponseError):
        subject._revalidate_cached_markers(tables)

    assert tables.invalidated_marker_selections == {("heating", 1)}
    assert subject._table_statuses == {}
    assert subject._table_revision == 5


def test_signatureless_permission_merge_does_not_invent_layout_evidence() -> None:
    """A selected layout with no declared signature remains unverified."""
    selected = profile(table_parameters=tuple((param, "test") for param in IDS))

    assert (
        ScheduleProfileResolver._merge_latest_permissions(
            selected, MAPPING, None, _TableProbeCache()
        )
        is None
    )


def test_profiles_require_evidence_and_are_immutable() -> None:
    """Profiles cannot accidentally inherit the uncertified example IDs."""
    assert all(p.id != "synthetic" for p in profiles.STANDARD_SCHEDULE_PROFILES)
    supplied = profile()
    assert supplied.identity == profiles.ScheduleProfileIdentity(**IDENTITY)
    with pytest.raises(ValidationError):
        supplied.identity.table = "other"
    for key in ("id", "evidence"):
        with pytest.raises(ValidationError):
            profile(**{key: " "})
    with pytest.raises(ValidationError):
        profile(identity={**IDENTITY, "family": True})
    with pytest.raises(ValidationError):
        profile(mappings=ScheduleMappings())
    for key in ("firmware_version", "controller", "table"):
        with pytest.raises(ValidationError):
            profile(identity={**IDENTITY, key: " "})
    with pytest.raises(ValidationError):
        profile(
            identity={**IDENTITY, "firmware_version": None},
            table_parameters=(),
        )


async def test_firmware_wildcard_requires_and_matches_active_table_signature() -> None:
    """A firmware-independent profile must validate its exact declared layout."""
    wildcard = profile(
        identity={**IDENTITY, "firmware_version": None},
        table_parameters=tuple((param, "test") for param in IDS),
    )
    layout = {
        param: {"name": "test", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    request = AsyncMock(side_effect=[controller_data(), layout, probe_data()])
    device = AsyncMock(
        return_value=Device(
            name="Test",
            version="unlisted-adapter-build",
            MAC="test",
            uptime=0,
            bus="BSB",
            busdest=0,
        )
    )
    subject = ScheduleProfileResolver(
        request=request,
        device=device,
        profiles=(wildcard,),
        table=None,
    )

    result = await subject.resolve("heating", 1)

    assert result.availability.enabled
    assert result.mapping == MAPPING
    assert request.await_count == 3


async def test_wildcard_marker_ambiguity_from_full_probe_revokes_selection() -> None:
    """A later full-table row cannot make an earlier marker choice stale."""
    identity = {**IDENTITY, "firmware_version": None}
    first_names = (
        "first-monday",
        "first-tuesday",
        "shared-marker-name",
        "first-thursday",
        "first-friday",
        "first-saturday",
        "first-sunday",
    )
    second_ids = ("9301", IDS[2], "9303", "9304", "9305", "9306", "9307")
    second_mapping = ScheduleMapping(**dict(zip(DAYS, second_ids, strict=True)))
    second_names = (
        "second-monday",
        "shared-marker-name",
        "second-wednesday",
        "second-thursday",
        "second-friday",
        "second-saturday",
        "second-sunday",
    )
    first = profile(
        id="wildcard-first",
        identity=identity,
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple(zip(IDS, first_names, strict=True)),
    )
    second = profile(
        id="wildcard-second",
        identity=identity,
        mappings=ScheduleMappings(heating={1: second_mapping}),
        table_parameters=tuple(zip(second_ids, second_names, strict=True)),
    )
    marker_response = {
        IDS[1]: {
            "name": first_names[1],
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
    }
    first_layout = {
        param: {
            "name": name,
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
        for param, name in zip(IDS, first_names, strict=True)
    }
    subject, request, _ = resolver(registry=(first, second))
    request.side_effect = [
        controller_data(),
        marker_response,
        first_layout,
        probe_data(),
    ]

    result = await subject.resolve("heating", 1)

    assert not result.availability.enabled
    assert result.availability.reason == "discovery_invalidated"
    assert result.mapping is None


async def test_same_profile_id_cannot_hide_a_new_decimal_marker_winner() -> None:
    """Revalidation compares layout signatures, not possibly duplicated IDs."""
    identity = {**IDENTITY, "firmware_version": None}
    first_ids = ("9001", "9002", "9003.1", "9004", "9005", "9006", "9007")
    first_names = (
        "first-monday",
        "first-tuesday",
        "shared-decimal-marker",
        "first-thursday",
        "first-friday",
        "first-saturday",
        "first-sunday",
    )
    second_ids = (
        "9301",
        "9003.1",
        "9303",
        "9304",
        "9305",
        "9306",
        "9307",
    )
    second_names = (
        "second-monday",
        "shared-decimal-marker",
        "second-wednesday",
        "second-thursday",
        "second-friday",
        "second-saturday",
        "second-sunday",
    )
    first_mapping = ScheduleMapping(**dict(zip(DAYS, first_ids, strict=True)))
    second_mapping = ScheduleMapping(**dict(zip(DAYS, second_ids, strict=True)))
    first = profile(
        id="duplicate-wildcard-id",
        identity=identity,
        mappings=ScheduleMappings(heating={1: first_mapping}),
        table_parameters=tuple(zip(first_ids, first_names, strict=True)),
    )
    second = profile(
        id="duplicate-wildcard-id",
        identity=identity,
        mappings=ScheduleMappings(heating={1: second_mapping}),
        table_parameters=tuple(zip(second_ids, second_names, strict=True)),
    )
    marker_response = {
        first_ids[1]: {
            "name": first_names[1],
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
    }
    first_layout = {
        param: {
            "name": name,
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
        for param, name in zip(first_ids, first_names, strict=True)
    }
    subject, request, _ = resolver(registry=(first, second))
    request.side_effect = [
        controller_data(),
        marker_response,
        first_layout,
        {param: entity() for param in first_ids},
    ]

    result = await subject.resolve("heating", 1)

    assert result.availability.retry_required
    assert result.availability.reason == "discovery_invalidated"
    assert result.mapping is None


@pytest.mark.parametrize(
    ("updated_marker", "updated_name", "second_marker", "expected_reason"),
    [
        ("9002", "later-layout", "9003", "discovery_invalidated"),
        ("9003.1", "second-marker", "9003.1", "discovery_invalidated"),
    ],
)
async def test_later_group_table_revalidates_wildcard_markers(
    updated_marker: str,
    updated_name: str,
    second_marker: str,
    expected_reason: str,
) -> None:
    """Later shared JC rows cannot preserve stale or superseded selection."""
    identity = {**IDENTITY, "firmware_version": None}
    first_ids = ("9001", "9002", "9004", "9005", "9006", "9007", "9008")
    first_names = (
        "first-monday",
        "first-tuesday",
        "first-wednesday",
        "first-thursday",
        "first-friday",
        "first-saturday",
        "first-sunday",
    )
    second_ids = (
        "9301",
        second_marker,
        "9303",
        "9304",
        "9305",
        "9306",
        "9307",
    )
    second_names = (
        "second-monday",
        "second-marker",
        "second-wednesday",
        "second-thursday",
        "second-friday",
        "second-saturday",
        "second-sunday",
    )
    later_ids = (
        updated_marker,
        "9401",
        "9402",
        "9403",
        "9404",
        "9405",
        "9406",
    )
    later_names = (
        updated_name,
        "later-tuesday",
        "later-wednesday",
        "later-thursday",
        "later-friday",
        "later-saturday",
        "later-sunday",
    )
    first_mapping = ScheduleMapping(**dict(zip(DAYS, first_ids, strict=True)))
    second_mapping = ScheduleMapping(**dict(zip(DAYS, second_ids, strict=True)))
    later_mapping = ScheduleMapping(**dict(zip(DAYS, later_ids, strict=True)))
    first = profile(
        id="wildcard-first",
        identity=identity,
        mappings=ScheduleMappings(heating={1: first_mapping}),
        table_parameters=tuple(zip(first_ids, first_names, strict=True)),
    )
    second = profile(
        id="wildcard-second",
        identity=identity,
        mappings=ScheduleMappings(heating={1: second_mapping}),
        table_parameters=tuple(zip(second_ids, second_names, strict=True)),
    )
    later = profile(
        id="wildcard-later-group",
        identity=identity,
        mappings=ScheduleMappings(hot_water=later_mapping),
        table_parameters=tuple(zip(later_ids, later_names, strict=True)),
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

    subject, request, _ = resolver(registry=(first, second, later))
    request.side_effect = [
        controller_data(),
        {
            first_ids[1]: {
                **layout(first_ids, first_names)[first_ids[1]],
                "readwrite": 1,
            }
        },
        layout(first_ids, first_names),
        {param: entity() for param in first_ids},
        (
            {
                param: row
                for param, row in layout(later_ids, later_names).items()
                if updated_marker != first_ids[1] or param != updated_marker
            }
        ),
        {param: entity() for param in later_ids},
    ]

    results = await subject.resolve_many((("heating", 1), ("hot_water", None)))

    assert results[0].availability.retry_required
    assert results[0].availability.reason == expected_reason
    assert results[0].mapping is None


async def test_assertion_only_winner_retries_after_competitor_proof_changes() -> None:
    """An assertion-only winner still depends on table-backed competitors."""
    exact = profile(
        id="assertion-only",
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=(),
    )
    alternate = profile(
        id="table-backed-alternate",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: OVERLAP_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in OVERLAP_IDS),
    )
    signature = (tuple((param, "alternate") for param in OVERLAP_IDS), 0)
    subject, _, _ = resolver(registry=(exact, alternate))
    subject._table_statuses[signature] = ("incompatible", True)
    subject._signature_revisions[signature] = 0
    candidates = (
        _ProfileCandidateState(
            exact.id, None, firmware_independent=False, status="match"
        ),
        _ProfileCandidateState(
            alternate.id,
            signature,
            firmware_independent=True,
            status="incompatible",
        ),
    )
    proof_revision = subject._proof_revision(None, candidates, ())
    subject._signature_revisions[signature] = 1
    subject._table_revision = 1
    resolution = _ScheduleResolution(
        ScheduleAvailability(
            kind="heating",
            circuit=1,
            status="enabled",
            reason="probe_compatible",
            source="profile",
            profile_id=exact.id,
        ),
        mapping=MAPPING,
        table_signature=None,
        candidates=candidates,
        proof_revision=proof_revision,
    )

    result = subject._finalize_batch((resolution,), _TableProbeCache())[0]

    assert result.availability.retry_required
    assert result.availability.reason == "discovery_invalidated"
    assert result.mapping is None


async def test_dhw_probe_does_not_invalidate_fresh_heating_results() -> None:
    """A second DHW failure must not invalidate fresh HC1/HC2 proofs."""
    hc1 = profile(
        id="independent-hc1",
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "hc1") for param in IDS),
    )
    hc2 = profile(
        id="independent-hc2",
        mappings=ScheduleMappings(heating={2: ALTERNATE_MAPPING}),
        table_parameters=tuple((param, "hc2") for param in ALTERNATE_IDS),
    )
    dhw = profile(
        id="independent-dhw",
        mappings=ScheduleMappings(hot_water=THIRD_MAPPING),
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
    incomplete_dhw[THIRD_IDS[0]] = {"error": 0}
    subject, request, _ = resolver(registry=(hc1, hc2, dhw))
    request.side_effect = [
        controller_data(),
        layout(IDS, "hc1"),
        {param: entity() for param in IDS},
        layout(ALTERNATE_IDS, "hc2"),
        {param: entity() for param in ALTERNATE_IDS},
        layout(THIRD_IDS, "dhw"),
        {param: entity() for param in THIRD_IDS},
        controller_data(),
        layout(IDS, "hc1"),
        {param: entity() for param in IDS},
        layout(ALTERNATE_IDS, "hc2"),
        {param: entity() for param in ALTERNATE_IDS},
        incomplete_dhw,
    ]

    first = await subject.resolve_many(
        (("heating", 1), ("heating", 2), ("hot_water", None))
    )
    second = await subject.resolve_many(
        (("heating", 1), ("heating", 2), ("hot_water", None))
    )

    assert all(result.availability.enabled for result in first)
    assert second[0].availability.enabled
    assert second[1].availability.enabled
    assert second[2].availability.retry_required


def test_finalizer_rejects_late_marker_ambiguity() -> None:
    """The batch finalizer rejects a marker tier with multiple fresh matches."""
    subject, _, _ = resolver()
    selected_signature = ((("9001", "Monday"), ("9002", "Tuesday")), 0)
    alternate_signature = ((("9003", "Monday"), ("9004", "Tuesday")), 0)
    candidates = (
        _ProfileCandidateState(
            "first", selected_signature, firmware_independent=True, status="match"
        ),
    )
    markers = (
        _MarkerCandidateState("first", selected_signature, "9002", "Tuesday"),
        _MarkerCandidateState("second", alternate_signature, "9004", "Tuesday"),
    )
    availability = ScheduleAvailability(
        kind="heating",
        circuit=1,
        status="enabled",
        reason="probe_compatible",
        source="profile",
        profile_id="first",
    )
    revision = subject._proof_revision(
        selected_signature, candidates, markers, ("heating", 1)
    )
    subject._table_statuses[selected_signature] = ("match", False)
    resolution = _ScheduleResolution(
        availability,
        mapping=MAPPING,
        table_signature=selected_signature,
        candidates=candidates,
        marker_candidates=markers,
        proof_revision=revision,
    )
    row = {"name": "Tuesday", "dataType": 9, "destination": 0, "error": 0}
    tables = _TableProbeCache(rows={("9002", 0): row, ("9004", 0): row})

    result = subject._finalize_batch((resolution,), tables)[0]

    assert result.availability.status == "unknown"
    assert result.availability.reason == "profile_ambiguous"
    assert result.mapping is None


def test_proofless_resolution_is_considered_current() -> None:
    """Manual or unresolved entries without automatic proof need no table check."""
    subject, _, _ = resolver()
    resolution = _ScheduleResolution(
        ScheduleAvailability(
            kind="heating", circuit=1, status="unknown", reason="profile_unknown"
        )
    )

    assert subject.proof_is_current(resolution)


async def test_exact_version_profile_keeps_incomplete_alternate_retryable() -> None:
    """The firmware-wildcard fallback must not loosen caller profiles."""
    asserted = profile(
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=(),
    )
    alternate = profile(
        id="custom-alternate",
        mappings=ScheduleMappings(heating={1: ALTERNATE_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in ALTERNATE_IDS),
    )
    subject, request, _ = resolver(registry=(asserted, alternate))
    request.side_effect = [controller_data(), {}, probe_data()]

    result = await subject.resolve("heating", 1)

    assert result.availability.retry_required
    assert result.mapping is None
    assert request.await_count == 2


async def test_incomplete_alternate_updates_do_not_revoke_a_validated_mapping() -> None:
    """An alternate layout remaining incomplete must not invalidate selected trust."""
    base = profile(
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    alternate = profile(
        id="alternate",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: ALTERNATE_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in ALTERNATE_IDS),
    )
    complete = {
        param: {"name": "test", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    marker_only = {
        IDS[1]: {
            "name": "test",
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
    }
    subject, request, _ = resolver(registry=(base, alternate))
    request.side_effect = [
        controller_data(),
        marker_only,
        complete,
        probe_data(),
        controller_data(),
        marker_only,
        complete,
        probe_data(),
    ]

    first = await subject.resolve("heating", 1)
    identity_key = subject.identity_key
    second = await subject.resolve("heating", 1)

    assert first.availability.enabled
    assert second.availability.enabled
    assert second.mapping == MAPPING
    assert subject.identity_key == identity_key


async def test_exact_firmware_retry_transition_invalidates_profile_identity() -> None:
    """An exact-profile competitor becoming inconclusive revokes cached trust."""
    exact = profile(
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    complete_but_wrong = {
        param: {"name": "wrong", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    subject, request, _ = resolver(registry=(exact,))
    request.side_effect = [controller_data(), complete_but_wrong, controller_data(), {}]

    first = await subject.resolve("heating", 1)
    old_identity = subject.identity_key
    second = await subject.resolve("heating", 1)

    assert first.availability.status == "incompatible"
    assert second.availability.retry_required
    assert subject.identity_key != old_identity


async def test_mixed_registry_retries_with_incomplete_candidate() -> None:
    """An exact-firmware candidate keeps retry priority in a mixed registry."""
    exact = profile(
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    exact_alternate = profile(
        id="exact-alternate",
        mappings=ScheduleMappings(heating={1: ALTERNATE_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in ALTERNATE_IDS),
    )
    wildcard_alternate = profile(
        id="wildcard-alternate",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: THIRD_MAPPING}),
        table_parameters=tuple((param, "third") for param in THIRD_IDS),
    )

    def layout(ids: tuple[str, ...], name: str) -> dict[str, Any]:
        return {
            param: {"name": name, "dataType": 9, "destination": 0, "error": 0}
            for param in ids
        }

    subject, request, _ = resolver(
        registry=(exact, exact_alternate, wildcard_alternate)
    )
    request.side_effect = [
        controller_data(),
        layout(IDS, "test"),
        layout(ALTERNATE_IDS, "alternate"),
        {},
    ]

    result = await subject.resolve("heating", 1)

    assert result.availability.retry_required
    assert result.mapping is None
    assert request.await_count == 4


async def test_shared_signature_keeps_exact_retry_strictness() -> None:
    """A wildcard probe cannot erase strict retry tracking for a shared table."""
    exact = profile(
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    wildcard = profile(
        id="wildcard-hc2",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={2: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    wrong = {
        param: {"name": "wrong", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    subject, request, _ = resolver(registry=(exact, wildcard))
    request.side_effect = [
        controller_data(),
        wrong,
        controller_data(),
        wrong,
        controller_data(),
        {},
    ]

    first = await subject.resolve("heating", 1)
    original_identity = subject.identity_key
    second = await subject.resolve("heating", 2)
    assert first.availability.status == "incompatible"
    assert second.availability.status == "incompatible"
    assert subject.identity_key == original_identity

    third = await subject.resolve("heating", 2)

    assert third.availability.retry_required
    assert subject.identity_key != original_identity


async def test_shared_id_probe_revalidates_previously_matched_signatures() -> None:
    """A response for shared IDs revokes a different signature's old match."""
    exact_hc1 = profile(
        id="exact-hc1",
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    wildcard_hc2 = profile(
        id="wildcard-hc2",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={2: MAPPING}),
        table_parameters=tuple((param, "alternate") for param in IDS),
    )
    exact_layout = {
        param: {"name": "test", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    changed_layout = {
        param: {"name": "third layout", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    subject, request, _ = resolver(registry=(exact_hc1, wildcard_hc2))
    request.side_effect = [
        controller_data(),
        exact_layout,
        probe_data(),
        controller_data(),
        changed_layout,
    ]

    first = await subject.resolve("heating", 1)
    old_identity = subject.identity_key
    second = await subject.resolve("heating", 2)

    assert first.availability.enabled
    assert second.availability.status == "incompatible"
    assert subject.identity_key != old_identity


@pytest.mark.parametrize("case", ["malformed", "incomplete", "omitted"])
async def test_partial_jc_observation_updates_only_explicitly_observed_rows(
    case: str,
) -> None:
    """Partial probes revoke old matches only when shared IDs disprove them."""
    exact_hc1 = profile(
        id="exact-hc1",
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    wildcard_hc2 = profile(
        id="wildcard-hc2",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={2: OVERLAP_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in OVERLAP_IDS),
    )
    response = {
        param: {
            "name": "alternate",
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
        for param in OVERLAP_IDS
        if case != "omitted" or param != IDS[0]
    }
    if case == "malformed":
        response[IDS[0]] = None
    elif case == "incomplete":
        response[IDS[0]] = {"error": 0}
    subject, request, _ = resolver(registry=(exact_hc1, wildcard_hc2))
    request.side_effect = [
        controller_data(),
        {param: entity(name="test", destination=0) for param in IDS},
        probe_data(),
        controller_data(),
        response,
    ]
    first = await subject.resolve("heating", 1)
    old_identity = subject.identity_key
    assert first.availability.enabled

    if case == "malformed":
        with pytest.raises(BSBLANMalformedResponseError):
            await subject.resolve("heating", 2)
        assert subject.identity_key != old_identity
    else:
        second = await subject.resolve("heating", 2)
        assert second.availability.retry_required
        assert (subject.identity_key != old_identity) is (case == "incomplete")


async def test_table_history_is_scoped_to_destination() -> None:
    """A matching ID/name signature at another destination is separate evidence."""
    destination_zero = profile(
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    destination_one = profile(
        id="destination-one",
        identity={**IDENTITY, "destination": 1},
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    subject, request, device = resolver(registry=(destination_zero, destination_one))
    device.side_effect = [
        Device(
            name="Test",
            version="test-build",
            MAC="test",
            uptime=0,
            bus="BSB",
            busdest=0,
        ),
        Device(
            name="Test",
            version="test-build",
            MAC="test",
            uptime=0,
            bus="BSB",
            busdest=1,
        ),
    ]

    def layout(destination: int) -> dict[str, Any]:
        return {param: entity(name="test", destination=destination) for param in IDS}

    request.side_effect = [
        controller_data(),
        layout(0),
        probe_data(),
        controller_data(),
        layout(1),
        probe_data(),
    ]

    assert (await subject.resolve("heating", 1)).availability.enabled
    assert (await subject.resolve("heating", 1)).availability.enabled


async def test_malformed_repeat_layout_revokes_previous_match() -> None:
    """Malformed fresh JC data still revokes a previously matched proof."""
    wildcard = profile(
        identity={**IDENTITY, "firmware_version": None},
        table_parameters=tuple((param, "test") for param in IDS),
    )
    complete = {
        param: {"name": "test", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    malformed = {**complete, IDS[0]: None}
    subject, request, _ = resolver(registry=(wildcard,))
    request.side_effect = [
        controller_data(),
        complete,
        probe_data(),
        controller_data(),
        malformed,
    ]

    assert (await subject.resolve("heating", 1)).availability.enabled
    previous_identity = subject.identity_key
    with pytest.raises(BSBLANMalformedResponseError):
        await subject.resolve("heating", 1)

    assert subject.identity_key != previous_identity


async def test_resolve_many_does_not_publish_group_invalidated_by_later_probe() -> None:
    """A later group JC response can revoke an earlier group's table proof."""
    exact_hc1 = profile(
        id="exact-hc1",
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    wildcard_hc2 = profile(
        id="wildcard-hc2",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={2: OVERLAP_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in OVERLAP_IDS),
    )
    exact_layout = {param: entity(name="test", destination=0) for param in IDS}
    changed_overlap = {
        param: entity(
            name="changed" if param == IDS[0] else "alternate",
            destination=0,
        )
        for param in OVERLAP_IDS
    }
    subject, request, _ = resolver(registry=(exact_hc1, wildcard_hc2))
    request.side_effect = [
        controller_data(),
        exact_layout,
        probe_data(),
        changed_overlap,
    ]

    result = await subject.resolve_many((("heating", 1), ("heating", 2)))

    assert [item.availability.status for item in result] == [
        "incompatible",
        "incompatible",
    ]
    assert all(item.mapping is None for item in result)


async def test_restored_layout_requires_fresh_values_for_earlier_group() -> None:
    """A later table restoration cannot reuse values from before a contradiction."""
    exact_hc1 = profile(
        id="exact-hc1",
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    exact_dhw = profile(
        id="exact-dhw",
        mappings=ScheduleMappings(hot_water=MAPPING),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    wildcard_hc1_hc2 = profile(
        id="wildcard-hc1-hc2",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: OVERLAP_MAPPING, 2: OVERLAP_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in OVERLAP_IDS),
    )
    wildcard_other_hc1 = profile(
        id="wildcard-other-hc1",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: THIRD_MAPPING}),
        table_parameters=tuple((param, "third") for param in THIRD_IDS),
    )
    exact_layout = {
        param: {"name": "test", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    alternate_layout = {
        param: {
            "name": "alternate",
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
        for param in OVERLAP_IDS
    }
    initial_alternate_layout = alternate_layout.copy()
    initial_alternate_layout[IDS[0]] = {
        "name": "test",
        "dataType": 9,
        "destination": 0,
        "error": 0,
    }
    incompatible_other_layout = {
        param: {
            "name": "wrong",
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
        for param in THIRD_IDS
    }
    incomplete_values = {param: entity() for param in IDS}
    incomplete_values.pop(IDS[3])
    subject, request, _ = resolver(
        registry=(exact_hc1, wildcard_hc1_hc2, wildcard_other_hc1, exact_dhw)
    )
    request.side_effect = [
        controller_data(),
        exact_layout,
        initial_alternate_layout,
        incompatible_other_layout,
        probe_data(),
        alternate_layout,
        {param: entity() for param in OVERLAP_IDS},
        exact_layout,
        incomplete_values,
    ]

    results = await subject.resolve_many(
        (("heating", 1), ("heating", 2), ("hot_water", None))
    )

    assert results[0].availability.retry_required
    assert results[0].availability.reason == "discovery_invalidated"
    assert results[0].mapping is None


async def test_marker_change_then_reversal_stays_invalidated_in_batch() -> None:
    """A transient higher-priority marker cannot revive a prior integer choice."""
    identity = {**IDENTITY, "firmware_version": None}
    hc1_ids = ("9001", "9002", "9004", "9005", "9006", "9007", "9008")
    hc1_names = (
        "hc1-monday",
        "hc1-tuesday",
        "hc1-wednesday",
        "hc1-thursday",
        "hc1-friday",
        "hc1-saturday",
        "hc1-sunday",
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
    hc2_ids = ("9501", "9003.1", "9503", "9504", "9505", "9506", "9507")
    hc2_names = (
        "hc2-monday",
        "decimal-marker",
        "hc2-wednesday",
        "hc2-thursday",
        "hc2-friday",
        "hc2-saturday",
        "hc2-sunday",
    )
    water_ids = ("9601", "9003.1", "9603", "9604", "9605", "9606", "9607")
    water_names = (
        "water-monday",
        "water-marker",
        "water-wednesday",
        "water-thursday",
        "water-friday",
        "water-saturday",
        "water-sunday",
    )
    mappings = (
        ScheduleMapping(**dict(zip(DAYS, hc1_ids, strict=True))),
        ScheduleMapping(**dict(zip(DAYS, decimal_ids, strict=True))),
        ScheduleMapping(**dict(zip(DAYS, hc2_ids, strict=True))),
        ScheduleMapping(**dict(zip(DAYS, water_ids, strict=True))),
    )
    candidates = (
        profile(
            id="batch-integer-hc1",
            identity=identity,
            mappings=ScheduleMappings(heating={1: mappings[0]}),
            table_parameters=tuple(zip(hc1_ids, hc1_names, strict=True)),
        ),
        profile(
            id="batch-decimal-hc1",
            identity=identity,
            mappings=ScheduleMappings(heating={1: mappings[1]}),
            table_parameters=tuple(zip(decimal_ids, decimal_names, strict=True)),
        ),
        profile(
            id="batch-hc2",
            identity=identity,
            mappings=ScheduleMappings(heating={2: mappings[2]}),
            table_parameters=tuple(zip(hc2_ids, hc2_names, strict=True)),
        ),
        profile(
            id="batch-water",
            identity=identity,
            mappings=ScheduleMappings(hot_water=mappings[3]),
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
        hc1_ids[1]: {
            "name": hc1_names[1],
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
    }
    subject, request, _ = resolver(registry=candidates)
    request.side_effect = [
        controller_data(),
        marker_response,
        layout(hc1_ids, hc1_names),
        {param: entity() for param in hc1_ids},
        layout(hc2_ids, hc2_names),
        {param: entity() for param in hc2_ids},
        layout(water_ids, water_names),
        {param: entity() for param in water_ids},
    ]

    results = await subject.resolve_many(
        (("heating", 1), ("heating", 2), ("hot_water", None))
    )

    assert results[0].availability.retry_required
    assert results[0].availability.reason == "discovery_invalidated"
    assert results[0].mapping is None


async def test_full_layout_marker_change_cannot_be_reverted_by_later_probe() -> None:
    """The selected full table can change a marker before later rows restore it."""
    identity = {**IDENTITY, "firmware_version": None}
    first_ids = ("9001", "9002", "9003.1", "9004", "9005", "9006", "9007")
    first_names = (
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
    water_ids = ("9003.1", "9401", "9402", "9403", "9404", "9405", "9406")
    water_names = (
        "water-monday",
        "water-tuesday",
        "water-wednesday",
        "water-thursday",
        "water-friday",
        "water-saturday",
        "water-sunday",
    )
    first_mapping = ScheduleMapping(**dict(zip(DAYS, first_ids, strict=True)))
    decimal_mapping = ScheduleMapping(**dict(zip(DAYS, decimal_ids, strict=True)))
    water_mapping = ScheduleMapping(**dict(zip(DAYS, water_ids, strict=True)))
    candidates = (
        profile(
            id="first-integer",
            identity=identity,
            mappings=ScheduleMappings(heating={1: first_mapping}),
            table_parameters=tuple(zip(first_ids, first_names, strict=True)),
        ),
        profile(
            id="second-decimal",
            identity=identity,
            mappings=ScheduleMappings(heating={1: decimal_mapping}),
            table_parameters=tuple(zip(decimal_ids, decimal_names, strict=True)),
        ),
        profile(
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
        first_ids[1]: {
            "name": first_names[1],
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
    }
    later_partial = layout(water_ids, water_names)
    later_partial.pop(water_ids[0])
    subject, request, _ = resolver(registry=candidates)
    request.side_effect = [
        controller_data(),
        marker_response,
        layout(first_ids, first_names),
        {param: entity() for param in first_ids},
        later_partial,
    ]

    results = await subject.resolve_many((("heating", 1), ("hot_water", None)))

    assert results[0].availability.retry_required
    assert results[0].availability.reason == "discovery_invalidated"
    assert results[0].mapping is None


async def test_batch_reselection_retries_after_later_probe_changes_competitor() -> None:
    """Batch discovery must reapply mixed-registry retry priority at the end."""
    rotated_ids = (*OVERLAP_IDS[1:], OVERLAP_IDS[0])
    rotated_mapping = ScheduleMapping(**dict(zip(DAYS, rotated_ids, strict=True)))
    exact_hc1 = profile(
        id="exact-hc1",
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    wildcard_hc1_alternate = profile(
        id="wildcard-hc1-alternate",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: OVERLAP_MAPPING}),
        table_parameters=tuple((param, "alternate") for param in OVERLAP_IDS),
    )
    wildcard_hc2 = profile(
        id="wildcard-hc2",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={2: rotated_mapping}),
        table_parameters=tuple((param, "third") for param in rotated_ids),
    )
    exact_layout = {
        param: {"name": "test", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    alternate_layout = {
        param: {
            "name": "test" if param == IDS[0] else "alternate",
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
        for param in OVERLAP_IDS
    }
    later_partial_layout = {
        IDS[0]: {"name": "test", "dataType": 9, "destination": 0, "error": 0}
    }
    subject, request, _ = resolver(
        registry=(exact_hc1, wildcard_hc1_alternate, wildcard_hc2)
    )
    request.side_effect = [
        controller_data(),
        exact_layout,
        alternate_layout,
        probe_data(),
        later_partial_layout,
    ]

    result = await subject.resolve_many((("heating", 1), ("heating", 2)))

    assert result[0].availability.retry_required
    assert result[0].mapping is None
    assert result[1].availability.retry_required


async def test_batch_retries_instead_of_switching_profiles() -> None:
    """An invalidated group retries instead of reusing another profile's values."""
    rotated_ids = (*OVERLAP_IDS[1:], OVERLAP_IDS[0])
    rotated_mapping = ScheduleMapping(**dict(zip(DAYS, rotated_ids, strict=True)))
    exact_hc1 = profile(
        id="exact-hc1",
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "test") for param in IDS),
    )
    wildcard_alternate = profile(
        id="wildcard-alternate",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: OVERLAP_MAPPING, 2: rotated_mapping}),
        table_parameters=tuple((param, "alternate") for param in OVERLAP_IDS),
    )
    exact_layout = {
        param: {"name": "test", "dataType": 9, "destination": 0, "error": 0}
        for param in IDS
    }
    initial_alternate_layout = {
        param: {
            "name": "test" if param == IDS[0] else "alternate",
            "dataType": 9,
            "destination": 0,
            "error": 0,
        }
        for param in OVERLAP_IDS
    }
    later_alternate_layout = {
        param: {"name": "alternate", "dataType": 9, "destination": 0, "error": 0}
        for param in OVERLAP_IDS
    }
    subject, request, _ = resolver(registry=(exact_hc1, wildcard_alternate))
    request.side_effect = [
        controller_data(),
        exact_layout,
        initial_alternate_layout,
        probe_data(),
        later_alternate_layout,
        {param: entity() for param in rotated_ids},
    ]

    result = await subject.resolve_many((("heating", 1), ("heating", 2)))

    assert result[0].availability.retry_required
    assert result[0].availability.reason == "discovery_invalidated"
    assert result[0].mapping is None
    assert result[1].availability.enabled


async def test_batch_retries_if_selected_signature_status_is_missing() -> None:
    """Never publish a candidate when its final signature evidence disappeared."""
    wildcard = profile(
        identity={**IDENTITY, "firmware_version": None},
        table_parameters=tuple((param, "test") for param in IDS),
    )
    subject, request, _ = resolver(registry=(wildcard,))

    async def handler(**kwargs: Any) -> dict[str, Any]:
        params = kwargs.get("params")
        if params is not None and params["Parameter"] == "6224,6225,6226":
            return controller_data()
        if "base_path" in kwargs:
            return {
                param: {
                    "name": "test",
                    "dataType": 9,
                    "destination": 0,
                    "error": 0,
                }
                for param in IDS
            }
        subject._table_statuses.clear()
        return probe_data()

    request.side_effect = handler

    result = (await subject.resolve_many((("heating", 1),)))[0]

    assert result.availability.retry_required
    assert result.mapping is None


async def test_repeated_id_probe_does_not_replay_stale_layout_response() -> None:
    """An intervening layout probe forces a fresh read before reusing same IDs."""
    first = profile(
        id="first",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "first") for param in IDS),
    )
    alternate = profile(
        id="overlap",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: OVERLAP_MAPPING}),
        table_parameters=tuple((param, "overlap") for param in OVERLAP_IDS),
    )
    repeated = profile(
        id="repeated",
        identity={**IDENTITY, "firmware_version": None},
        mappings=ScheduleMappings(heating={1: MAPPING}),
        table_parameters=tuple((param, "repeated") for param in IDS),
    )

    def rows(ids: tuple[str, ...], name: str) -> dict[str, Any]:
        return {
            param: {"name": name, "dataType": 9, "destination": 0, "error": 0}
            for param in ids
        }

    subject, request, _ = resolver(registry=(first, alternate, repeated))
    request.side_effect = [
        controller_data(),
        rows(IDS, "first"),
        {IDS[0]: {"name": "overlap", "dataType": 9, "destination": 0, "error": 0}},
        probe_data(),
        probe_data(),
    ]

    result = await subject.resolve("heating", 1)

    assert result.availability.retry_required
    assert result.mapping is None
    jc_calls = [
        call.kwargs
        for call in request.await_args_list
        if call.kwargs.get("base_path", "").startswith("/JC=")
    ]
    assert len(jc_calls) == 2


async def test_exact_identity_probes_only_the_candidate_ids() -> None:
    """Weekdays come from the profile, never response order or names."""
    subject, request, device = resolver(
        probe=dict(reversed(list(probe_data().items())))
    )
    result = await subject.resolve("heating", 1)
    assert result.availability.enabled
    assert not result.availability.repair_required
    assert not result.availability.retry_required
    assert result.availability.profile_id == "synthetic"
    assert result.availability.source == "profile"
    assert result.mapping == MAPPING
    assert result.response == probe_data()
    device.assert_awaited_once_with()
    assert [call.kwargs for call in request.await_args_list] == [
        {"params": {"Parameter": "6224,6225,6226"}},
        {"params": {"Parameter": ",".join(IDS)}},
    ]


@pytest.mark.parametrize("table", [None, "other-table"])
async def test_table_is_not_inferred_from_matching_firmware(table: str | None) -> None:
    """No active-table assertion means no certified weekday meaning."""
    subject, request, _ = resolver(table=table)
    result = await subject.resolve("heating", 1)
    assert result.availability.status == "unknown"
    assert result.availability.repair_required
    assert result.mapping is None
    assert request.await_count == (0 if table is None else 1)


async def test_empty_registry_never_performs_network_discovery() -> None:
    """Uncertified built-ins do not introduce startup or polling overhead."""
    subject, request, device = resolver(registry=())
    result = await subject.resolve("hot_water", None)
    assert result.availability.reason == "profile_unknown"
    request.assert_not_awaited()
    device.assert_not_awaited()


@pytest.mark.parametrize(
    "change",
    [
        {"version": "other"},
        {"bus": "LPB"},
        {"busdest": 1},
        {"busdest": False},
        {"busdest": 0.0},
        {"bus": None},
        {"busdest": None},
    ],
)
async def test_adapter_identity_mismatch_never_probes_days(
    change: dict[str, Any],
) -> None:
    """Profiles are scoped to bus, destination and exact adapter build."""
    subject, request, _ = resolver(device_changes=change)
    result = await subject.resolve("heating", 1)
    assert result.availability.status == "unknown"
    assert request.await_count <= 1


@pytest.mark.parametrize("param", ["6224", "6225", "6226"])
async def test_controller_identity_mismatch_never_probes_days(param: str) -> None:
    """Same adapter firmware cannot certify a different controller."""
    identity = controller_data()
    identity[param]["value"] = "OTHER" if param == "6224" else "999"
    subject, request, _ = resolver(identity=identity)
    result = await subject.resolve("heating", 1)
    assert result.availability.reason == "profile_unknown"
    assert request.await_count == 1


async def test_ambiguous_profiles_fail_closed_per_group() -> None:
    """Registry order must not decide weekday meaning."""
    subject, request, _ = resolver(registry=(profile(), profile(id="duplicate")))
    result = await subject.resolve("heating", 1)
    assert result.availability.reason == "profile_ambiguous"
    assert result.availability.repair_required
    assert request.await_count == 1


async def test_resolve_many_identifies_once_and_keeps_groups_independent() -> None:
    """Unsupported HC2 does not disable HC1 or hot water."""
    subject, request, device = resolver()
    request.side_effect = [controller_data(), probe_data(), probe_data()]
    results = await subject.resolve_many(
        (("heating", 1), ("heating", 2), ("hot_water", None))
    )
    assert [result.availability.status for result in results] == [
        "enabled",
        "unknown",
        "enabled",
    ]
    assert results[1].availability.reason == "mapping_unknown"
    assert request.await_count == 3
    assert device.await_count == 1


@pytest.mark.parametrize("text", ["06:00-24:00", "22:00-06:00", "##:##-##:##"])
async def test_correct_types_do_not_require_supported_interval_codec(text: str) -> None:
    """Probe compatibility is not a claim about interval codec support."""
    subject, _, _ = resolver(probe={param: entity(text) for param in IDS})
    assert (await subject.resolve("heating", 1)).availability.enabled


@pytest.mark.parametrize("value", [None, "", "---", "None"])
async def test_inactive_probe_requires_retry(value: str | None) -> None:
    """An inactive value is not proof of a wrong mapping."""
    subject, _, _ = resolver(probe={param: entity(value) for param in IDS})
    availability = (await subject.resolve("heating", 1)).availability
    assert availability.retry_required
    assert not availability.repair_required


@pytest.mark.parametrize("error", [42, 256, 261])
async def test_transient_device_errors_require_retry(error: int) -> None:
    """Only a known unsupported-parameter code is a conclusive mismatch."""
    subject, _, _ = resolver(
        probe={param: entity("5", error=error, dataType=0) for param in IDS}
    )
    assert (await subject.resolve("heating", 1)).availability.retry_required


@pytest.mark.parametrize(
    "bad",
    [entity(error=7), entity(dataType=0), entity(dataType=True), entity(dataType="9")],
)
async def test_conclusive_probe_mismatch_disables_the_group(
    bad: dict[str, Any],
) -> None:
    """Every weekday must be present and have exact expected type metadata."""
    response = probe_data()
    response[IDS[-1]] = bad
    subject, _, _ = resolver(probe=response)
    availability = (await subject.resolve("heating", 1)).availability
    assert availability.status == "incompatible"
    assert availability.repair_required
    assert not availability.retry_required


async def test_missing_data_takes_precedence_over_a_possible_mismatch() -> None:
    """An incomplete response is retried rather than saved as a mapping repair."""
    response = {IDS[0]: entity(error=7)}
    subject, _, _ = resolver(probe=response)
    assert (await subject.resolve("heating", 1)).availability.retry_required


@pytest.mark.parametrize(
    "bad", [[], {IDS[0]: None}, {IDS[0]: entity(7)}, {IDS[0]: entity(error=True)}]
)
async def test_malformed_probe_is_not_a_mapping_repair(bad: Any) -> None:
    """Broken responses preserve malformed-response classification."""
    subject, _, _ = resolver(probe=bad)
    with pytest.raises(BSBLANMalformedResponseError):
        await subject.resolve("heating", 1)


async def test_connection_failure_is_not_cached_as_wrong_mapping() -> None:
    """Caller retries can recover using the very same client and profile."""
    subject, request, _ = resolver()
    request.side_effect = [
        controller_data(),
        BSBLANConnectionError(),
        controller_data(),
        probe_data(),
    ]
    with pytest.raises(BSBLANConnectionError):
        await subject.resolve("heating", 1)
    assert (await subject.resolve("heating", 1)).availability.enabled


@pytest.mark.parametrize(
    ("replacement", "status"),
    [
        ({}, "retry"),
        ({"6224": entity(error=7)}, "retry"),
        ({"6224": entity(error=42)}, "retry"),
        ({"6224": entity(None)}, "retry"),
        (
            {
                "6224": entity(error=7),
                "6225": entity("211", dataType=0),
                "6226": entity("127", dataType=0),
            },
            "unknown",
        ),
        (
            {
                "6224": entity("TEST-CONTROLLER", dataType=0),
                "6225": entity("211", dataType=0),
                "6226": entity("127", dataType=0),
            },
            "unknown",
        ),
        (
            {
                "6224": entity("TEST-CONTROLLER", dataType=7),
                "6225": entity("not-a-number", dataType=0),
                "6226": entity("127", dataType=0),
            },
            "unknown",
        ),
    ],
)
async def test_identity_failures_are_conservative(
    replacement: dict[str, Any], status: str
) -> None:
    """Incomplete identity takes precedence over an unsupported fact."""
    subject, request, _ = resolver(identity=replacement)
    availability = (await subject.resolve("heating", 1)).availability
    assert availability.status == status
    assert availability.retry_required is (status == "retry")
    assert request.await_count == 1


@pytest.mark.parametrize(
    "bad", [[], {"6224": None}, {"6224": entity(211)}, {"6224": {"value": "test"}}]
)
async def test_malformed_identity_keeps_response_error(bad: Any) -> None:
    """Malformed identity is not evidence that a different mapping is needed."""
    subject, _, _ = resolver(identity=bad)
    with pytest.raises(BSBLANMalformedResponseError):
        await subject.resolve("heating", 1)


async def test_duplicate_identity_with_disjoint_groups_is_not_ambiguous() -> None:
    """Different evidence profiles can independently certify HC1 and DHW."""
    subject, request, _ = resolver(
        registry=(
            profile(mappings=ScheduleMappings(heating={1: MAPPING})),
            profile(id="dhw-only", mappings=ScheduleMappings(hot_water=MAPPING)),
        )
    )
    request.side_effect = [controller_data(), probe_data(), probe_data()]
    results = await subject.resolve_many((("heating", 1), ("hot_water", None)))
    assert [item.availability.profile_id for item in results] == [
        "synthetic",
        "dhw-only",
    ]


@pytest.mark.parametrize(
    ("param", "digits"),
    [
        ("6225", "\u0662\u0661\u0661"),
        ("6226", "\u0661\u0662\u0667"),
        ("6225", "\uff12\uff11\uff11"),
        ("6226", "\uff11\uff12\uff17"),
    ],
)
async def test_controller_numbers_reject_unicode_digit_lookalikes(
    param: str,
    digits: str,
) -> None:
    """Numeric identity checks intentionally accept ASCII decimal text only."""
    identity = controller_data()
    identity[param]["value"] = digits
    subject, request, _ = resolver(identity=identity)
    result = await subject.resolve("heating", 1)
    assert result.availability.reason == "identity_unsupported"
    assert request.await_count == 1


async def test_multiple_resolutions_are_sequential_and_return_a_tuple() -> None:
    """Keep awaited resolution eager and non-overlapping on a slow bus."""
    hot_water_ids = tuple(str(9101 + index) for index in range(7))
    hot_water = ScheduleMapping(**dict(zip(DAYS, hot_water_ids, strict=True)))
    subject, request, _ = resolver(
        registry=(
            profile(
                mappings=ScheduleMappings(heating={1: MAPPING}, hot_water=hot_water)
            ),
        )
    )
    active = 0
    seen: list[str] = []

    async def handler(**kwargs: Any) -> dict[str, Any]:
        nonlocal active
        active += 1
        try:
            assert active == 1
            parameters = kwargs["params"]["Parameter"]
            seen.append(parameters)
            await asyncio.sleep(0)
            if parameters == "6224,6225,6226":
                return controller_data()
            return {param: entity() for param in parameters.split(",")}
        finally:
            active -= 1

    request.side_effect = handler
    result = await subject.resolve_many((("heating", 1), ("hot_water", None)))
    assert isinstance(result, tuple)
    assert [item.availability.kind for item in result] == ["heating", "hot_water"]
    assert all(item.availability.enabled for item in result)
    assert seen == ["6224,6225,6226", ",".join(IDS), ",".join(hot_water_ids)]


async def test_table_probe_leaves_other_destination_status_untouched() -> None:
    """Rows from one bus destination say nothing about another destination."""
    subject, request, _ = resolver()
    other = ((("9001", "Monday"),), 7)
    subject._table_statuses[other] = ("match", False)
    request.side_effect = [{"9001": None}]

    await subject._table_response(("9001",), 0, _TableProbeCache())

    assert subject._table_statuses[other] == ("match", False)
