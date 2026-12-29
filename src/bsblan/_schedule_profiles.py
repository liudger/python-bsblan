"""Read-only schedule identity matching and candidate compatibility probes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import TYPE_CHECKING, Any, Literal, cast

from ._permissions import read_write_permission
from ._schedule_default import (
    DEFAULT_BASE_IDS,
    default_profiles,
    has_time_switch_category,
)
from ._schedule_tables import TableKey, TableStatus, table_status
from ._transport import is_not_found
from .exceptions import (
    BSBLANConnectionError,
    BSBLANInvalidParameterError,
    BSBLANMalformedResponseError,
    BSBLANScheduleMappingError,
    BSBLANUnsupportedFeatureError,
)
from .models import DataType
from .schedule_profiles import (
    ScheduleAvailability,
    ScheduleCandidateProbe,
    ScheduleKind,
)
from .schedules import WEEKDAYS, DaySchedule, ScheduleMapping

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .models import Device
    from .schedule_profiles import ScheduleProfile


type _TableSignatureKey = tuple[tuple[tuple[str, str], ...], int]
_MISSING_TABLE_ROW = object()


@dataclass(frozen=True)
class _ProfileCandidateState:
    """Capture the profile alternatives used to justify one selected mapping."""

    profile_id: str
    table_signature: _TableSignatureKey | None
    firmware_independent: bool
    status: TableStatus


@dataclass(frozen=True)
class _MarkerCandidateState:
    """Retain competing Tuesday markers for later fresh-row revalidation."""

    profile_id: str
    table_signature: _TableSignatureKey
    parameter: str
    expected_name: str


@dataclass
class _TableProbeCache:
    """Reuse a response only while no later JC request can have superseded it."""

    responses: dict[TableKey, dict[str, Any]] = dataclass_field(default_factory=dict)
    latest_key: TableKey | None = None
    rows: dict[tuple[str, int], Any] = dataclass_field(default_factory=dict)
    permissions: dict[tuple[str, int], dict[str, Any] | None] = dataclass_field(
        default_factory=dict
    )
    marker_selections: dict[tuple[ScheduleKind, int | None], _MarkerSelection] = (
        dataclass_field(default_factory=dict)
    )
    invalidated_marker_selections: set[tuple[ScheduleKind, int | None]] = (
        dataclass_field(default_factory=set)
    )
    categories: dict[str, Any] | None = None
    categories_unsupported: bool = False


@dataclass(frozen=True)
class _MarkerSelection:
    """Persist a successful marker decision for cross-call invalidation."""

    profile_id: str
    table_signature: _TableSignatureKey
    candidates: tuple[_MarkerCandidateState, ...]


@dataclass(frozen=True)
class _ScheduleProofRevision:
    """Version the table signatures and marker choice that justified a result."""

    epoch: int
    signatures: tuple[tuple[_TableSignatureKey, int], ...]
    marker_group: tuple[ScheduleKind, int | None] | None = None
    marker_revision: int = 0


@dataclass(frozen=True)
class _ScheduleResolution:
    """Keep the verified mapping and exact probe response together internally."""

    availability: ScheduleAvailability
    mapping: ScheduleMapping | None = None
    response: dict[str, Any] | None = None
    structure: dict[str, Any] | None = None
    table_signature: _TableSignatureKey | None = None
    candidates: tuple[_ProfileCandidateState, ...] = ()
    marker_candidates: tuple[_MarkerCandidateState, ...] = ()
    proof_revision: _ScheduleProofRevision | None = None


@dataclass(frozen=True)
class _TableProbe:
    """Keep a fresh layout response, including permission evidence, with its status."""

    status: TableStatus
    response: dict[str, Any] | None = None


def _entity(raw: Any) -> dict[str, Any]:
    """Require raw entity fields before drawing compatibility conclusions."""
    if (
        not isinstance(raw, dict)
        or "value" not in raw
        or type(raw.get("error")) is not int
        or (raw["value"] is not None and not isinstance(raw["value"], str))
    ):
        msg = "Invalid schedule profile probe entity"
        raise BSBLANMalformedResponseError(msg)
    return raw


def _envelope(raw: Any) -> dict[str, Any]:
    """Reject non-object JSON instead of treating it as absent parameters."""
    if not isinstance(raw, dict):
        msg = "Invalid schedule profile probe response"
        raise BSBLANMalformedResponseError(msg)
    return raw


def _parameter_compatibility(
    response: dict[str, Any], param: str
) -> Literal["enabled", "retry", "incompatible"]:
    """Classify one candidate ID without inferring any weekday meaning."""
    if param not in response:
        return "retry"
    raw = _entity(response[param])
    if raw["error"] == 7:
        return "incompatible"
    if raw["error"] or raw["value"] in {None, "", "---", "None"}:
        return "retry"
    if type(raw.get("dataType")) is not int or raw["dataType"] != DataType.TIMEPROG:
        return "incompatible"
    return "enabled"


def _programs_parse(mapping: ScheduleMapping, response: dict[str, Any]) -> bool:
    """Require all seven values to be time programs the library understands."""
    try:
        for day in WEEKDAYS:
            DaySchedule.from_bsblan_format(response[getattr(mapping, day)]["value"])
    except ValueError:
        return False
    return True


def _select_markers(
    candidates: list[
        tuple[ScheduleProfile, ScheduleMapping, _TableSignatureKey, str, str]
    ],
    response: dict[str, Any],
) -> tuple[list[tuple[ScheduleProfile, ScheduleMapping]], bool]:
    """Return the preferred marker matches and whether any marker was unreadable.

    A decimal row that was returned but cannot be read blocks the integer layout.
    """
    decimal: list[tuple[ScheduleProfile, ScheduleMapping]] = []
    integer: list[tuple[ScheduleProfile, ScheduleMapping]] = []
    incomplete = False
    decimal_unreadable = False
    for profile, mapping, signature, marker, name in candidates:
        status = table_status(response, ((marker, name),), signature[1])
        if status == "match":
            bucket = decimal if _is_decimal_parameter_id(marker) else integer
            bucket.append((profile, mapping))
        elif status == "retry":
            incomplete = True
            decimal_unreadable |= (
                _is_decimal_parameter_id(marker) and marker in response
            )
    return decimal or ([] if decimal_unreadable else integer), incomplete


def _identity_field_status(
    response: dict[str, Any], param: str, expected: DataType
) -> Literal["valid", "retry", "unsupported"]:
    """Classify one controller field without short-circuiting peer validation."""
    if param not in response:
        return "retry"
    raw = _entity(response[param])
    if raw["error"] == 7:
        return "unsupported"
    if (
        raw["error"]
        or raw["value"] in {None, "", "---", "None"}
        or raw.get("dataType") is None
    ):
        return "retry"
    if type(raw["dataType"]) is not int or raw["dataType"] != expected:
        return "unsupported"
    return "valid"


def _controller_values(response: dict[str, Any]) -> tuple[list[str] | None, str]:
    """Validate all controller fields and keep incomplete-data priority."""
    values: list[str] = []
    outcomes = set()
    for param, expected in (
        ("6224", DataType.STRING),
        ("6225", DataType.PLAIN_NUMBER),
        ("6226", DataType.PLAIN_NUMBER),
    ):
        status = _identity_field_status(response, param, expected)
        outcomes.add(status)
        if status == "valid":
            values.append(response[param]["value"])
    if "retry" in outcomes:
        return None, "identity_incomplete"
    if "unsupported" in outcomes or not all(
        re.fullmatch(r"\d+", value, flags=re.ASCII) for value in values[1:]
    ):
        return None, "identity_unsupported"
    return values, "identity_matched"


def _selection_failure(
    verified_count: int,
    *,
    incomplete: bool,
    firmware_independent_candidates: bool,
) -> tuple[Literal["retry", "unknown", "incompatible"], str] | None:
    """Require conclusive and unique table evidence before selecting a profile."""
    if incomplete and not firmware_independent_candidates:
        return "retry", "table_incomplete"
    if verified_count > 1:
        return "unknown", "profile_ambiguous"
    if verified_count == 1:
        return None
    if incomplete:
        return "retry", "table_incomplete"
    return "incompatible", "table_incompatible"


def _profile_table_signature(
    profile: ScheduleProfile, mapping: ScheduleMapping
) -> _TableSignatureKey | None:
    """Return this group's declared signature, if it has an active-table check."""
    if not profile.table_parameters:
        return None
    names = dict(profile.table_parameters)
    expected = tuple(
        (getattr(mapping, day), names[getattr(mapping, day)]) for day in WEEKDAYS
    )
    return expected, profile.identity.destination


def _prior_table_status(
    response: dict[str, Any],
    expected: tuple[tuple[str, str], ...],
    destination: int,
    requested_ids: tuple[str, ...],
    previous_status: TableStatus,
) -> TableStatus | None:
    """Use overlapping fresh rows to update a prior signature conservatively."""
    requested = set(requested_ids)
    overlapping = tuple((param, name) for param, name in expected if param in requested)
    if not overlapping:
        return None
    if len(overlapping) == len(expected):
        try:
            return table_status(response, expected, destination)
        except BSBLANMalformedResponseError:
            return "retry"
    outcomes = {
        _overlap_row_status(response, param, name, destination, previous_status)
        for param, name in overlapping
    }
    if previous_status == "retry" or "retry" in outcomes:
        return "retry"
    if "incompatible" in outcomes:
        return "incompatible"
    return "retry" if previous_status == "incompatible" else None


def _overlap_row_status(
    response: dict[str, Any],
    param: str,
    name: str,
    destination: int,
    previous_status: TableStatus,
) -> TableStatus | None:
    """Classify one shared row; omission only reopens an earlier mismatch."""
    if param not in response:
        return "retry" if previous_status == "incompatible" else None
    try:
        return table_status(response, ((param, name),), destination)
    except BSBLANMalformedResponseError:
        return "retry"


def _marker_row_status(
    candidate: _MarkerCandidateState, rows: dict[tuple[str, int], Any]
) -> TableStatus:
    """Classify the latest observation of one competing marker row."""
    destination = candidate.table_signature[1]
    row = rows.get((candidate.parameter, destination), _MISSING_TABLE_ROW)
    if row is _MISSING_TABLE_ROW:
        return "retry"
    return table_status(
        {candidate.parameter: row},
        ((candidate.parameter, candidate.expected_name),),
        destination,
    )


def _latest_permission_row(
    previous: dict[str, Any] | None, response: dict[str, Any], param: str
) -> dict[str, Any] | None:
    """Keep an observed denial sticky without inventing permission evidence."""
    denied = isinstance(previous, dict) and read_write_permission(previous) is False
    if param not in response:
        return previous if denied else None
    raw = response[param]
    if not isinstance(raw, dict):
        return None
    if not denied:
        return raw
    flags = {
        field: previous[field]
        for field in ("readonly", "readwrite")
        if field in previous
    }
    return {**raw, **flags}


def _is_decimal_parameter_id(param: str) -> bool:
    """Treat dotted parameter IDs as decimal rows without numeric coercion."""
    return "." in param


def _ordered_unique_parameters(parameters: tuple[str, ...]) -> tuple[str, ...]:
    """Keep one probe per ID while prioritizing decimal rows before integer rows."""
    seen: set[str] = set()
    decimal: list[str] = []
    integer: list[str] = []
    for param in parameters:
        if param in seen:
            continue
        seen.add(param)
        if _is_decimal_parameter_id(param):
            decimal.append(param)
        else:
            integer.append(param)
    return (*decimal, *integer)


class ScheduleProfileResolver:
    """Refresh identity and probe candidates without caching failures or writing."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        request: Callable[..., Awaitable[dict[str, Any]]],
        device: Callable[[], Awaitable[Device]],
        profiles: tuple[ScheduleProfile, ...],
        table: str | None,
        guard: Callable[[], object] = lambda: None,
        default: bool = False,
    ) -> None:
        """Capture immutable profile declarations and the deployment table ID."""
        self._request = request
        self._device = device
        self._profiles = profiles
        self._table = table
        self._guard = guard
        self._default = default
        self._identity_key: object = None
        self._table_statuses: dict[_TableSignatureKey, tuple[TableStatus, bool]] = {}
        self._signature_revisions: dict[_TableSignatureKey, int] = {}
        self._table_epoch = 0
        self._latest_table_rows: dict[tuple[str, int], Any] = {}
        self._marker_selections: dict[
            tuple[ScheduleKind, int | None], _MarkerSelection
        ] = {}
        self._marker_revisions: dict[tuple[ScheduleKind, int | None], int] = {}
        self._table_revision = 0

    @property
    def identity_key(self) -> object:
        """Return the latest installation identity and observed table revision."""
        return self._identity_key, self._table_revision

    @property
    def cache_identity_key(self) -> object:
        """Return cache-wide identity, excluding group-local signature changes."""
        return self._identity_key, self._table_epoch

    def proof_is_current(self, resolution: _ScheduleResolution) -> bool:
        """Check only the table evidence that justified a cached resolution."""
        if resolution.proof_revision is None:
            return True
        return resolution.proof_revision == self._proof_revision(
            resolution.table_signature,
            resolution.candidates,
            resolution.marker_candidates,
            (resolution.availability.kind, resolution.availability.circuit),
        )

    async def _checked_request(
        self, params: dict[str, str] | None = None, *, base_path: str | None = None
    ) -> dict[str, Any]:
        """Reject metadata or transport changes while a probe is in flight."""
        before = self._guard()
        response = (
            await self._request(params=params)
            if params is not None
            else await self._request(base_path=base_path)
        )
        if self._guard() != before:
            raise BSBLANScheduleMappingError(
                kind="discovery", circuit=None, reason="metadata_changed"
            )
        return _envelope(response)

    async def _identity(self) -> tuple[dict[str, Any] | None, str]:
        """Read identity facts, never derive active-table meaning from values."""
        if not self._profiles:
            return None, "profile_unknown"
        if not (
            self._default
            or self._table
            or any(p.table_parameters for p in self._profiles)
        ):
            return None, "table_unknown"
        self._guard()
        device = await self._device()
        self._guard()
        if device.bus not in {"BSB", "LPB"} or type(device.busdest) is not int:
            return None, "bus_unknown_or_unsupported"
        response = await self._checked_request({"Parameter": "6224,6225,6226"})
        values, reason = _controller_values(response)
        if values is None and not (self._default and reason == "identity_unsupported"):
            return None, reason
        identity = {
            "firmware_version": device.version,
            "bus": device.bus,
            "destination": device.busdest,
            "controller": values[0] if values else None,
            "family": int(values[1]) if values else None,
            "variant": int(values[2]) if values else None,
            "table": self._table,
        }
        return identity, "identity_matched"

    async def resolve(
        self, kind: ScheduleKind, circuit: int | None
    ) -> _ScheduleResolution:
        """Resolve one group using fresh identity and seven read-only values."""
        return (await self.resolve_many(((kind, circuit),)))[0]

    async def resolve_many(
        self, groups: tuple[tuple[ScheduleKind, int | None], ...]
    ) -> tuple[_ScheduleResolution, ...]:
        """Share one fresh identity read across independent group probes."""
        if not groups:
            return ()
        identity, reason = await self._identity()
        identity_key = tuple(identity.items()) if identity is not None else None
        if self._identity_key is not None and identity_key != self._identity_key:
            self._table_statuses.clear()
            self._signature_revisions.clear()
            self._table_epoch += 1
            self._latest_table_rows.clear()
            self._marker_selections.clear()
            self._marker_revisions.clear()
            self._table_revision += 1
        self._identity_key = identity_key
        tables = _TableProbeCache()
        resolutions = []
        for kind, circuit in groups:
            resolution = await self._resolve(kind, circuit, identity, reason, tables)
            resolutions.append(resolution)
            if (
                resolution.availability.enabled
                and resolution.marker_candidates
                and resolution.table_signature is not None
                and resolution.availability.profile_id is not None
            ):
                group = (kind, circuit)
                tables.marker_selections[group] = _MarkerSelection(
                    resolution.availability.profile_id,
                    resolution.table_signature,
                    resolution.marker_candidates,
                )
        return self._finalize_batch(tuple(resolutions), tables)

    def _finalize_batch(
        self,
        resolutions: tuple[_ScheduleResolution, ...],
        tables: _TableProbeCache,
    ) -> tuple[_ScheduleResolution, ...]:
        """Do not publish mappings contradicted by later table or marker rows."""
        finalized = []
        for resolution in resolutions:
            failure = self._batch_failure(resolution, tables)
            if failure is None:
                finalized.append(resolution)
                continue
            status, reason = failure
            finalized.append(
                _ScheduleResolution(
                    resolution.availability.model_copy(
                        update={"status": status, "reason": reason}
                    )
                )
            )
        self._remember_marker_selections(finalized)
        return tuple(finalized)

    def _batch_failure(
        self, resolution: _ScheduleResolution, tables: _TableProbeCache
    ) -> tuple[Literal["retry", "unknown", "incompatible"], str] | None:
        """Explain why a later probe revoked an enabled result, if it did."""
        if not resolution.availability.enabled or not resolution.candidates:
            return None
        group = (resolution.availability.kind, resolution.availability.circuit)
        if group in tables.invalidated_marker_selections:
            return "retry", "discovery_invalidated"
        return (
            self._marker_selection_failure(resolution, tables)
            or self._candidate_failure(resolution)
            or self._proof_failure(resolution)
        )

    def _candidate_failure(
        self, resolution: _ScheduleResolution
    ) -> tuple[Literal["retry", "unknown", "incompatible"], str] | None:
        """Reapply unique-winner selection to the latest table statuses."""
        candidates = []
        for candidate in resolution.candidates:
            if candidate.table_signature is None:
                status = candidate.status
            else:
                current = self._table_statuses.get(candidate.table_signature)
                status = "retry" if current is None else current[0]
            candidates.append((candidate, status))
        verified = tuple(
            candidate for candidate, status in candidates if status == "match"
        )
        failure = _selection_failure(
            len(verified),
            incomplete=any(status == "retry" for _, status in candidates),
            firmware_independent_candidates=all(
                candidate.firmware_independent for candidate, _ in candidates
            ),
        )
        if failure is not None:
            return failure
        winner = verified[0]
        if (
            winner.profile_id != resolution.availability.profile_id
            or winner.table_signature != resolution.table_signature
        ):
            return "retry", "discovery_invalidated"
        return None

    def _proof_failure(
        self, resolution: _ScheduleResolution
    ) -> tuple[Literal["retry"], str] | None:
        """Require fresh values when any signature behind the choice changed."""
        signature_dependency = (
            resolution.table_signature is not None
            or any(
                candidate.table_signature is not None
                for candidate in resolution.candidates
            )
            or bool(resolution.marker_candidates)
        )
        if signature_dependency and not self.proof_is_current(resolution):
            return "retry", "discovery_invalidated"
        return None

    def _remember_marker_selections(
        self, resolutions: list[_ScheduleResolution]
    ) -> None:
        """Keep published marker decisions for cross-call revalidation."""
        for resolution in resolutions:
            availability = resolution.availability
            if (
                availability.enabled
                and resolution.marker_candidates
                and resolution.table_signature is not None
                and availability.profile_id is not None
            ):
                group = (availability.kind, availability.circuit)
                self._marker_selections[group] = _MarkerSelection(
                    availability.profile_id,
                    resolution.table_signature,
                    resolution.marker_candidates,
                )

    def _proof_revision(
        self,
        table_signature: _TableSignatureKey | None,
        candidates: tuple[_ProfileCandidateState, ...],
        marker_candidates: tuple[_MarkerCandidateState, ...],
        marker_group: tuple[ScheduleKind, int | None] | None = None,
    ) -> _ScheduleProofRevision:
        """Snapshot only signatures whose evidence selected this resolution."""
        signatures = []
        for signature in (
            table_signature,
            *(candidate.table_signature for candidate in candidates),
            *(candidate.table_signature for candidate in marker_candidates),
        ):
            if signature is not None and signature not in signatures:
                signatures.append(signature)
        return _ScheduleProofRevision(
            self._table_epoch,
            tuple(
                (signature, self._signature_revisions.get(signature, 0))
                for signature in signatures
            ),
            marker_group,
            self._marker_revisions.get(marker_group, 0)
            if marker_group is not None
            else 0,
        )

    @staticmethod
    def _marker_selection_failure(
        resolution: _ScheduleResolution, tables: _TableProbeCache
    ) -> tuple[Literal["retry", "unknown", "incompatible"], str] | None:
        """Fail closed if later rows change the marker-selected wildcard winner."""
        return ScheduleProfileResolver._marker_state_failure(
            resolution.availability.profile_id,
            resolution.table_signature,
            resolution.marker_candidates,
            tables.rows,
        )

    @staticmethod
    def _marker_state_failure(
        profile_id: str | None,
        table_signature: _TableSignatureKey | None,
        candidates: tuple[_MarkerCandidateState, ...],
        rows: dict[tuple[str, int], Any],
    ) -> tuple[Literal["retry", "unknown", "incompatible"], str] | None:
        """Compare current rows with the exact selected profile and table layout."""
        if not candidates or table_signature is None:
            return None
        statuses = [
            (candidate, _marker_row_status(candidate, rows)) for candidate in candidates
        ]
        matches = [candidate for candidate, status in statuses if status == "match"]
        decimal = [
            candidate
            for candidate in matches
            if _is_decimal_parameter_id(candidate.parameter)
        ]
        unreadable = any(
            status == "retry"
            and _is_decimal_parameter_id(candidate.parameter)
            and rows.get(
                (candidate.parameter, candidate.table_signature[1]),
                _MISSING_TABLE_ROW,
            )
            is not _MISSING_TABLE_ROW
            for candidate, status in statuses
        )
        selected = decimal or ([] if unreadable else matches)
        incomplete = any(status == "retry" for _, status in statuses)
        if len(selected) > 1:
            return "unknown", "profile_ambiguous"
        if not selected:
            return (
                ("retry", "table_incomplete")
                if incomplete
                else ("incompatible", "table_incompatible")
            )
        if (
            selected[0].profile_id != profile_id
            or selected[0].table_signature != table_signature
        ):
            return "retry", "discovery_invalidated"
        return None

    def _revalidate_cached_markers(self, tables: _TableProbeCache) -> None:
        """Invalidate cached and in-progress trust when fresh JC rows change markers."""
        for group, selection in tuple(self._marker_selections.items()):
            try:
                failure = self._marker_state_failure(
                    selection.profile_id,
                    selection.table_signature,
                    selection.candidates,
                    self._latest_table_rows,
                )
            except BSBLANMalformedResponseError:
                self._table_statuses.clear()
                self._signature_revisions.clear()
                self._table_epoch += 1
                self._marker_selections.clear()
                self._marker_revisions.clear()
                self._table_revision += 1
                raise
            if failure is not None:
                del self._marker_selections[group]
                self._marker_revisions[group] = self._marker_revisions.get(group, 0) + 1
                self._table_revision += 1
        for group, selection in tables.marker_selections.items():
            if group in tables.invalidated_marker_selections:
                continue
            try:
                failure = self._marker_state_failure(
                    selection.profile_id,
                    selection.table_signature,
                    selection.candidates,
                    self._latest_table_rows,
                )
            except BSBLANMalformedResponseError:
                self._table_statuses.clear()
                self._signature_revisions.clear()
                self._table_epoch += 1
                self._marker_selections.clear()
                self._marker_revisions.clear()
                tables.invalidated_marker_selections.add(group)
                self._table_revision += 1
                raise
            if failure is not None:
                tables.invalidated_marker_selections.add(group)
                self._marker_revisions[group] = self._marker_revisions.get(group, 0) + 1
                self._table_revision += 1

    @staticmethod
    def _matches_identity(profile: ScheduleProfile, identity: dict[str, Any]) -> bool:
        """Treat only firmware None as wildcard; keep all other identity facts exact."""
        expected = profile.identity.model_dump()
        if identity["table"] is None and profile.table_parameters:
            expected["table"] = None
        for identity_field in (
            "bus",
            "destination",
            "controller",
            "family",
            "variant",
            "table",
        ):
            if expected[identity_field] != identity[identity_field]:
                return False
        firmware = expected["firmware_version"]
        return firmware is None or firmware == identity["firmware_version"]

    @staticmethod
    def _merge_latest_permissions(
        profile: ScheduleProfile,
        mapping: ScheduleMapping,
        structure: dict[str, Any] | None,
        tables: _TableProbeCache,
    ) -> dict[str, Any] | None:
        """Keep the newest overlapping JC permission flags for write preflight."""
        signature = _profile_table_signature(profile, mapping)
        if structure is None and signature is not None:
            return None
        result = {
            param: raw.copy() if isinstance(raw, dict) else raw
            for param, raw in (structure or {}).items()
        }
        if signature is None:
            destination = profile.identity.destination
            params = tuple(getattr(mapping, day) for day in WEEKDAYS)
        else:
            _, destination = signature
            params = tuple(param for param, _ in signature[0])
        for param in params:
            row_key = (param, destination)
            latest = tables.permissions.get(row_key)
            if (
                not isinstance(latest, dict)
                or read_write_permission(latest) is not False
            ):
                continue
            current = result.get(param)
            merged = current.copy() if isinstance(current, dict) else {}
            merged.update(latest)
            result[param] = merged
        return result or structure

    async def _table_response(
        self,
        requested_ids: tuple[str, ...],
        destination: int,
        tables: _TableProbeCache,
    ) -> dict[str, Any]:
        """Read one JC tuple once, then update shared overlap and permission rows."""
        key = (requested_ids, destination)
        if key not in tables.responses or tables.latest_key != key:
            tables.responses[key] = await self._fetch_table(requested_ids, tables)
            tables.latest_key = key
            self._observe_rows(
                requested_ids, destination, tables.responses[key], tables
            )
        response = tables.responses[key]
        self._refresh_table_statuses(requested_ids, destination, response)
        return response

    async def _fetch_table(
        self, requested_ids: tuple[str, ...], tables: _TableProbeCache
    ) -> dict[str, Any]:
        """Request JC rows; a malformed envelope revokes all table trust."""
        try:
            return await self._checked_request(
                base_path="/JC=" + ",".join(requested_ids)
            )
        except BSBLANMalformedResponseError:
            self._revoke_table_trust(tables)
            raise

    def _revoke_table_trust(self, tables: _TableProbeCache) -> None:
        """Discard all table and marker evidence after an unreadable response."""
        self._table_statuses.clear()
        self._signature_revisions.clear()
        self._table_epoch += 1
        self._marker_selections.clear()
        self._marker_revisions.clear()
        tables.invalidated_marker_selections.update(tables.marker_selections)
        self._table_revision += 1

    def revoke_observed_tables(self) -> None:
        """Revoke trust when a JC request outside discovery was unreadable."""
        self._revoke_table_trust(_TableProbeCache())

    def observe_table_rows(
        self, requested_ids: tuple[str, ...], response: dict[str, Any]
    ) -> None:
        """Apply JC rows fetched outside discovery to all destination-bound proofs."""
        if self._identity_key is None:
            return
        identity = dict(cast("tuple[tuple[str, Any], ...]", self._identity_key))
        destination = identity["destination"]
        self._observe_rows(requested_ids, destination, response, _TableProbeCache())
        self._refresh_table_statuses(requested_ids, destination, response)

    def _observe_rows(
        self,
        requested_ids: tuple[str, ...],
        destination: int,
        response: dict[str, Any],
        tables: _TableProbeCache,
    ) -> None:
        """Record latest layout and permission rows, then recheck markers."""
        for param in requested_ids:
            row_key = (param, destination)
            layout_row = response.get(param, _MISSING_TABLE_ROW)
            tables.rows[row_key] = layout_row
            self._latest_table_rows[row_key] = layout_row
            tables.permissions[row_key] = _latest_permission_row(
                tables.permissions.get(row_key), response, param
            )
        self._revalidate_cached_markers(tables)

    def _refresh_table_statuses(
        self,
        requested_ids: tuple[str, ...],
        destination: int,
        response: dict[str, Any],
    ) -> None:
        """Apply overlapping rows to previously observed signatures."""
        for (expected, prior_destination), (status, strictness) in tuple(
            self._table_statuses.items()
        ):
            if prior_destination != destination:
                continue
            current = _prior_table_status(
                response, expected, destination, requested_ids, status
            )
            if current is not None:
                self._record_table_status(
                    expected,
                    destination,
                    current,
                    strict_incomplete_selection=strictness,
                )

    async def _verify_table(
        self,
        profile: ScheduleProfile,
        mapping: ScheduleMapping,
        tables: _TableProbeCache,
        *,
        strict_incomplete_selection: bool,
    ) -> _TableProbe:
        """Check only this group's declared layout; reuse probes within one call."""
        signature = _profile_table_signature(profile, mapping)
        if signature is None:
            return _TableProbe("match")
        expected, destination = signature
        requested = tuple(param for param, _ in expected)
        response = await self._table_response(requested, destination, tables)
        status = table_status(response, expected, destination)
        self._record_table_status(
            expected,
            destination,
            status,
            strict_incomplete_selection=strict_incomplete_selection,
        )
        return _TableProbe(status, response)

    def _record_table_status(
        self,
        expected: tuple[tuple[str, str], ...],
        destination: int,
        status: TableStatus,
        *,
        strict_incomplete_selection: bool,
    ) -> None:
        """Retain strict retry provenance for each signature of a JC response."""
        signature = (expected, destination)
        previous = self._table_statuses.get(signature)
        strictness = strict_incomplete_selection
        if previous is not None:
            previous_status, previous_strictness = previous
            strictness = previous_strictness or strictness
            if previous_status != status:
                match_changed = (previous_status == "match") != (status == "match")
                retry_priority_changed = strictness and "retry" in {
                    previous_status,
                    status,
                }
                if match_changed or retry_priority_changed:
                    self._table_revision += 1
                    self._signature_revisions[signature] = (
                        self._signature_revisions.get(signature, 0) + 1
                    )
        self._table_statuses[signature] = (status, strictness)

    def _matching_candidates(
        self, kind: ScheduleKind, circuit: int | None, identity: dict[str, Any]
    ) -> tuple[list[tuple[ScheduleProfile, ScheduleMapping]], str]:
        """Find source-declared groups without querying or inferring weekday IDs."""
        matches = [
            profile
            for profile in self._profiles
            if self._matches_identity(profile, identity)
        ]
        candidates = []
        for profile in matches:
            mapping = (
                profile.mappings.hot_water
                if kind == "hot_water"
                else profile.mappings.heating.get(circuit)
            )
            if mapping is not None:
                candidates.append((profile, mapping))
        return candidates, "mapping_unknown" if matches else "profile_unknown"

    @staticmethod
    def _availability(
        common: dict[str, Any],
        status: Literal["enabled", "unknown", "incompatible", "retry"],
        reason: str,
    ) -> _ScheduleResolution:
        """Build one non-enabled schedule outcome without a mapping payload."""
        return _ScheduleResolution(
            ScheduleAvailability(**common, status=status, reason=reason)
        )

    async def _marker_preferred_probe(
        self,
        common: dict[str, Any],
        candidates: list[tuple[ScheduleProfile, ScheduleMapping]],
        tables: _TableProbeCache,
    ) -> (
        tuple[
            ScheduleProfile,
            ScheduleMapping,
            _TableProbe,
            tuple[_MarkerCandidateState, ...],
        ]
        | _ScheduleResolution
    ):
        """Select one wildcard candidate from Tuesday marker rows."""
        marker_candidates: list[
            tuple[ScheduleProfile, ScheduleMapping, _TableSignatureKey, str, str]
        ] = []
        for profile, mapping in candidates:
            signature = cast(
                "_TableSignatureKey", _profile_table_signature(profile, mapping)
            )
            expected, _ = signature
            marker = mapping.tuesday
            marker_candidates.append(
                (profile, mapping, signature, marker, dict(expected)[marker])
            )
        destination = marker_candidates[0][2][1]
        marker_ids = _ordered_unique_parameters(
            tuple(marker for _, _, _, marker, _ in marker_candidates)
        )
        marker_response = await self._table_response(marker_ids, destination, tables)
        selected, marker_incomplete = _select_markers(
            marker_candidates, marker_response
        )
        marker_states = [
            _MarkerCandidateState(profile.id, signature, marker, name)
            for profile, _, signature, marker, name in marker_candidates
        ]
        if not selected:
            return self._availability(
                common,
                "retry" if marker_incomplete else "incompatible",
                "table_incomplete" if marker_incomplete else "table_incompatible",
            )
        if len(selected) > 1:
            return self._availability(common, "unknown", "profile_ambiguous")
        profile, mapping = selected[0]
        selection_signature = cast(
            "_TableSignatureKey", _profile_table_signature(profile, mapping)
        )
        group = (cast("ScheduleKind", common["kind"]), common["circuit"])
        tables.marker_selections[group] = _MarkerSelection(
            profile.id, selection_signature, tuple(marker_states)
        )
        probe = await self._verify_table(
            profile,
            mapping,
            tables,
            strict_incomplete_selection=False,
        )
        return profile, mapping, probe, tuple(marker_states)

    async def _candidate_probes(
        self,
        common: dict[str, Any],
        candidates: list[tuple[ScheduleProfile, ScheduleMapping]],
        tables: _TableProbeCache,
    ) -> (
        tuple[
            list[tuple[ScheduleProfile, ScheduleMapping, _TableProbe]],
            bool,
            tuple[_MarkerCandidateState, ...],
        ]
        | _ScheduleResolution
    ):
        """Probe either marker-selected wildcard candidates or all candidates."""
        strict_incomplete_selection = any(
            profile.identity.firmware_version is not None for profile, _ in candidates
        )
        if len(candidates) > 1 and not strict_incomplete_selection:
            marker_probe = await self._marker_preferred_probe(
                common, candidates, tables
            )
            if isinstance(marker_probe, _ScheduleResolution):
                return marker_probe
            profile, mapping, probe, marker_states = marker_probe
            return (
                [(profile, mapping, probe)],
                strict_incomplete_selection,
                marker_states,
            )

        probes = []
        for profile, mapping in candidates:
            result = await self._verify_table(
                profile,
                mapping,
                tables,
                strict_incomplete_selection=strict_incomplete_selection,
            )
            probes.append((profile, mapping, result))
        return probes, strict_incomplete_selection, ()

    def _selected_probe(
        self,
        common: dict[str, Any],
        probes: list[tuple[ScheduleProfile, ScheduleMapping, _TableProbe]],
        tables: _TableProbeCache,
        *,
        strict_incomplete_selection: bool,
    ) -> (
        tuple[
            ScheduleProfile,
            ScheduleMapping,
            dict[str, Any] | None,
            _TableSignatureKey | None,
            tuple[_ProfileCandidateState, ...],
        ]
        | _ScheduleResolution
    ):
        """Resolve one unique verified candidate from probed table responses."""
        verified = []
        candidate_states = []
        incomplete = False
        for profile, mapping, result in probes:
            signature = _profile_table_signature(profile, mapping)
            status = result.status
            if signature is not None and signature in self._table_statuses:
                status = self._table_statuses[signature][0]
            candidate_states.append(
                _ProfileCandidateState(
                    profile.id,
                    signature,
                    profile.identity.firmware_version is None,
                    status,
                )
            )
            if status == "match":
                response = result.response
                if signature is not None:
                    request_key = (
                        tuple(param for param, _ in signature[0]),
                        signature[1],
                    )
                    response = tables.responses.get(request_key, response)
                verified.append((profile, mapping, response, signature))
            incomplete |= status == "retry"
        failure = _selection_failure(
            len(verified),
            incomplete=incomplete,
            firmware_independent_candidates=not strict_incomplete_selection,
        )
        if failure is not None:
            status, reason = failure
            return self._availability(common, status, reason)
        profile, mapping, table_response, signature = verified[0]
        return profile, mapping, table_response, signature, tuple(candidate_states)

    async def _group_candidates(
        self,
        kind: ScheduleKind,
        circuit: int | None,
        identity: dict[str, Any],
        tables: _TableProbeCache,
    ) -> tuple[
        list[tuple[ScheduleProfile, ScheduleMapping]],
        Literal["profile", "default"],
        str,
    ]:
        """Offer matching profiles, else the common layout where /JK declares it."""
        candidates, reason = self._matching_candidates(kind, circuit, identity)
        if candidates or reason != "profile_unknown" or not self._default:
            return candidates, "profile", reason
        if tables.categories is None and not tables.categories_unsupported:
            try:
                tables.categories = await self._checked_request(base_path="/JK=ALL")
            except BSBLANConnectionError as err:
                if not is_not_found(err.__cause__):
                    raise
                tables.categories_unsupported = True
        if tables.categories is None:
            return [], "default", "category_unsupported"
        if not has_time_switch_category(
            tables.categories,
            DEFAULT_BASE_IDS[(kind, circuit)],
            identity["destination"],
        ):
            return [], "default", "category_missing"
        candidates = [
            (
                profile,
                cast(
                    "ScheduleMapping",
                    profile.mappings.hot_water
                    if kind == "hot_water"
                    else profile.mappings.heating.get(circuit),
                ),
            )
            for profile in default_profiles(identity["bus"], identity["destination"])
        ]
        return candidates, "default", reason

    async def _resolve(
        self,
        kind: ScheduleKind,
        circuit: int | None,
        identity: dict[str, Any] | None,
        reason: str,
        tables: _TableProbeCache,
    ) -> _ScheduleResolution:
        """Require a unique matching group before requesting its candidate IDs."""
        common: dict[str, Any] = {"kind": kind, "circuit": circuit}
        if identity is None:
            return self._availability(
                common,
                "retry" if reason == "identity_incomplete" else "unknown",
                reason,
            )

        candidates, source, missing_reason = await self._group_candidates(
            kind, circuit, identity, tables
        )
        if not candidates:
            return self._availability(
                common,
                "incompatible" if missing_reason.startswith("category_") else "unknown",
                missing_reason,
            )

        candidate_probes = await self._candidate_probes(common, candidates, tables)
        if isinstance(candidate_probes, _ScheduleResolution):
            return candidate_probes
        probes, strict_incomplete_selection, marker_candidates = candidate_probes

        selected = self._selected_probe(
            common,
            probes,
            tables,
            strict_incomplete_selection=strict_incomplete_selection,
        )
        if isinstance(selected, _ScheduleResolution):
            return selected
        return await self._probe_values(
            common, source, selected, marker_candidates, tables
        )

    async def _probe_values(
        self,
        common: dict[str, Any],
        source: Literal["profile", "default"],
        selected: tuple[
            ScheduleProfile,
            ScheduleMapping,
            dict[str, Any] | None,
            _TableSignatureKey | None,
            tuple[_ProfileCandidateState, ...],
        ],
        marker_candidates: tuple[_MarkerCandidateState, ...],
        tables: _TableProbeCache,
    ) -> _ScheduleResolution:
        """Read the selected week's values and bind them to their table proof."""
        profile, mapping, table_response, signature, candidate_states = selected

        structure = self._merge_latest_permissions(
            profile,
            mapping,
            table_response,
            tables,
        )
        response = await self._checked_request(
            {"Parameter": ",".join(getattr(mapping, name) for name in WEEKDAYS)}
        )
        signature = _profile_table_signature(profile, mapping)
        if signature is not None:
            current_table_status = self._table_statuses.get(signature)
            if current_table_status is not None and current_table_status[0] != "match":
                table_status_result = current_table_status[0]
                return _ScheduleResolution(
                    ScheduleAvailability(
                        **common,
                        status=table_status_result,
                        reason="table_incomplete"
                        if table_status_result == "retry"
                        else "table_incompatible",
                        source=source,
                        profile_id=profile.id,
                    ),
                    table_signature=signature,
                )

        status = self.compatibility(mapping, response)
        if (
            source == "default"
            and status == "enabled"
            and not _programs_parse(mapping, response)
        ):
            status = "incompatible"
        availability = ScheduleAvailability(
            **common,
            status=status,
            reason={
                "enabled": "probe_compatible",
                "retry": "probe_incomplete",
                "incompatible": "probe_incompatible",
            }[status],
            source=source,
            profile_id=profile.id,
        )
        return _ScheduleResolution(
            availability,
            mapping if availability.enabled else None,
            response,
            structure,
            signature,
            candidate_states,
            marker_candidates,
            self._proof_revision(
                signature,
                candidate_states,
                marker_candidates,
                (common["kind"], common["circuit"]),
            ),
        )

    @staticmethod
    def compatibility(
        mapping: ScheduleMapping, response: dict[str, Any]
    ) -> Literal["enabled", "retry", "incompatible"]:
        """Incomplete data takes precedence over conclusive incompatibilities."""
        outcomes = {
            _parameter_compatibility(response, getattr(mapping, name))
            for name in WEEKDAYS
        }
        if "retry" in outcomes:
            return "retry"
        if "incompatible" in outcomes:
            return "incompatible"
        return "enabled"

    async def probe_candidate(self, candidate_id: str) -> ScheduleCandidateProbe:
        """Read the bounded decimal DHW candidate without enabling it."""
        if candidate_id != "rvs21_211_127_dhw_decimal":
            raise BSBLANInvalidParameterError(candidate_id)
        self._guard()
        device = await self._device()
        self._guard()
        if device.bus not in {"BSB", "LPB"}:
            msg = "Schedule candidate probes require an explicit BSB or LPB bus"
            raise BSBLANUnsupportedFeatureError(msg)
        # This candidate remains diagnostic outside a matching standard profile.
        mapping = ScheduleMapping(
            monday="561",
            tuesday="561.1",
            wednesday="561.2",
            thursday="561.3",
            friday="561.4",
            saturday="561.5",
            sunday="561.6",
        )
        params = tuple(getattr(mapping, name) for name in WEEKDAYS)
        response = await self._checked_request({"Parameter": ",".join(params)})
        outcomes = {
            param: _parameter_compatibility(response, param) for param in params
        }
        retry = tuple(param for param, status in outcomes.items() if status == "retry")
        incompatible = tuple(
            param for param, status in outcomes.items() if status == "incompatible"
        )
        status: Literal["retry", "incompatible", "compatible"] = "compatible"
        if retry:
            status = "retry"
        elif incompatible:
            status = "incompatible"
        return ScheduleCandidateProbe(
            candidate_id=candidate_id,
            evidence="docs/schedule-profiles.md#decimal-rvs21-profile",
            mapping=mapping,
            status=status,
            incompatible_parameters=incompatible,
            retry_parameters=retry,
        )
