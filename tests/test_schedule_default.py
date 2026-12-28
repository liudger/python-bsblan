"""The default schedule layout for controllers without a specific profile."""

from __future__ import annotations

import pytest

from bsblan._schedule_default import (
    WEEKDAY_NAMES,
    default_profiles,
    has_time_switch_category,
)
from bsblan.exceptions import BSBLANMalformedResponseError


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
    [(501, 516, True), (501, 507, True), (501, 506, False), (500, 516, False)],
)
def test_category_must_start_at_base_and_cover_the_week(
    low: int, high: int, *, found: bool
) -> None:
    """A category has to span all seven integer weekdays."""
    response = {"1": {"name": "x", "min": low, "max": high}}

    assert has_time_switch_category(response, 501) is found


@pytest.mark.parametrize("category", [{"name": "x"}, {"min": 501, "max": "516"}, None])
def test_category_without_integer_bounds_is_malformed(category: object) -> None:
    """Unreadable category bounds never count as absent evidence."""
    with pytest.raises(BSBLANMalformedResponseError):
        has_time_switch_category({"1": category}, 501)
