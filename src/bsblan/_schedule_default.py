"""The common time-switch layout used when no specific profile matches."""

from __future__ import annotations

from typing import Any, Literal

from .exceptions import BSBLANMalformedResponseError
from .schedule_profiles import ScheduleKind, ScheduleProfile, ScheduleProfileIdentity
from .schedules import WEEKDAYS, ScheduleMapping, ScheduleMappings

# BSB-LAN's ENUM_WEEKDAY_* strings (commit f83a22d, upstream spelling retained).
# Languages without their own strings show one of these.
WEEKDAY_NAMES: dict[str, tuple[str, ...]] = {
    "cs": ("Pondělí", "Úterý", "Středa", "Čtvrtek", "Pátek", "Sobota", "Neděle"),
    "de": (
        "Montag",
        "Dienstag",
        "Mittwoch",
        "Donnerstag",
        "Freitag",
        "Samstag",
        "Sonntag",
    ),
    "en": (
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ),
    "fr": ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"),
    "hu": ("Hétfő", "Kedd", "Szerda", "Csütörtök", "Pétek", "Szombat", "Vasárnap"),
    "it": (
        "Lunedì",
        "Martedì",
        "Mercoledì",
        "Giovedì",
        "Venerdì",
        "Sabato",
        "Domenica",
    ),
    "pl": (
        "Poniedziałek",
        "Wtorek",
        "Środa",
        "Czwartek",
        "Piątek",
        "Sobota",
        "Niedziela",
    ),
    "ru": (
        "Понедельник",
        "Вторник",
        "Среда",
        "Четверг",
        "Пятница",
        "Суббота",
        "Воскресенье",
    ),
}

DEFAULT_BASE_IDS: dict[tuple[ScheduleKind, int | None], int] = {
    ("heating", 1): 501,
    ("heating", 2): 521,
    ("hot_water", None): 561,
}

_EVIDENCE = "docs/superpowers/specs/2026-12-28-default-schedule-layout-design.md"


def _mapping(base: int, *, decimal: bool) -> ScheduleMapping:
    """Build weekday IDs such as 501..507, or 501 and 501.1..501.6."""
    ids = (
        f"{base}.{day}" if decimal and day else str(base + (0 if decimal else day))
        for day in range(len(WEEKDAYS))
    )
    return ScheduleMapping(**dict(zip(WEEKDAYS, ids, strict=True)))


def default_profiles(
    bus: Literal["BSB", "LPB"], destination: int
) -> tuple[ScheduleProfile, ...]:
    """Declare both layouts in every language for one bus destination."""
    profiles = []
    for decimal in (True, False):
        layout = "decimal" if decimal else "integer"
        hc1, hc2, dhw = (
            _mapping(base, decimal=decimal) for base in DEFAULT_BASE_IDS.values()
        )
        for language, names in WEEKDAY_NAMES.items():
            profiles.append(
                ScheduleProfile(
                    id=f"default-{layout}-{language}",
                    evidence=_EVIDENCE,
                    identity=ScheduleProfileIdentity(
                        firmware_version=None,
                        bus=bus,
                        destination=destination,
                        controller="default",
                        family=0,
                        variant=0,
                        table=f"default-{layout}-{language}",
                    ),
                    mappings=ScheduleMappings(heating={1: hc1, 2: hc2}, hot_water=dhw),
                    table_parameters=tuple(
                        (getattr(mapping, day), name)
                        for mapping in (hc1, hc2, dhw)
                        for day, name in zip(WEEKDAYS, names, strict=True)
                    ),
                )
            )
    return tuple(profiles)


def has_time_switch_category(
    response: dict[str, Any], base: int, destination: int
) -> bool:
    """Require a /JK category that starts at the base ID and can hold a week.

    Bounds may be decimal. The shortest week ends at base.6; /JC verifies that
    every individual weekday row actually exists. LPB listings include other
    devices, so a category without this destination's dev_id does not count.
    """
    found = False
    for category in response.values():
        if not isinstance(category, dict) or any(
            type(category.get(bound)) not in (int, float) for bound in ("min", "max")
        ):
            msg = "Invalid parameter category response"
            raise BSBLANMalformedResponseError(msg)
        found |= (
            category.get("dev_id") == destination
            and category["min"] == base
            and round(category["max"] - base, 1) >= 0.6
        )
    return found
