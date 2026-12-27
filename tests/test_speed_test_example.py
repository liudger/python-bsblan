"""The speed-test example exposes a low-volume read-only schedule benchmark."""

from __future__ import annotations

import importlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from bsblan import ScheduleAvailability
from tests.test_control_roundtrip import EXAMPLES


@pytest.fixture
def speed_test_module(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Import the speed-test example from examples/."""
    monkeypatch.syspath_prepend(str(EXAMPLES))
    return importlib.import_module("speed_test")


async def test_schedule_discovery_benchmark_is_read_only_and_forces_refresh(
    speed_test_module: Any,
) -> None:
    """Time the library's discovery method without authorizing any writes."""
    availability = (
        ScheduleAvailability(
            kind="heating", circuit=1, status="enabled", reason="layout_verified"
        ),
        ScheduleAvailability(
            kind="hot_water", circuit=None, status="retry", reason="probe_incomplete"
        ),
    )
    client = MagicMock()
    client.discover_schedules = AsyncMock(return_value=availability)

    suite = speed_test_module.build_schedule_discovery_suite(client)
    case = suite.cases[0]

    assert len(suite.cases) == 1
    assert case.param_count == 0
    assert case.result_summary is not None
    result = await speed_test_module.run_test(
        case.short_name,
        case.fn,
        num_runs=1,
        warmup_runs=0,
        result_summary=case.result_summary,
    )

    assert result.details == (
        "HC1: enabled (layout_verified); DHW: retry (probe_incomplete)"
    )
    client.discover_schedules.assert_awaited_once_with(refresh=True)


def test_schedule_discovery_is_opt_in_for_all_suites(
    speed_test_module: Any,
) -> None:
    """A general speed-test run must not add schedule bus traffic by default."""
    args = speed_test_module.parse_args(["--suite", "all"])
    selected = speed_test_module.select_suite_keys(args.suite)
    assert "schedule-discovery" not in selected

    explicit = speed_test_module.parse_args(["--suite", "schedule-discovery"])
    assert speed_test_module.select_suite_keys(explicit.suite) == ["schedule-discovery"]
    assert explicit.runs is None
    assert explicit.warmup is None
    assert speed_test_module.suite_run_counts("schedule-discovery", explicit) == (
        1,
        0,
    )
    assert speed_test_module.suite_run_counts("basic", args) == (
        speed_test_module.DEFAULT_TEST_RUNS,
        speed_test_module.DEFAULT_WARMUP_RUNS,
    )
