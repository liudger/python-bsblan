# RVS21 integer and decimal schedule profiles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Select integer or decimal schedule IDs from the active system table, independently of adapter firmware version.

**Architecture:** Keep integer and decimal mappings as separate per-group profiles. Match exact controller/bus/destination identity, use one Tuesday-marker `/JC` probe (decimal IDs before integer IDs) to choose among overlapping wildcard candidates, then verify the selected profile with complete active `/JC` signatures and compatible `/JQ` values. For wildcard-only built-ins a unique complete marker/layout path wins over incomplete alternates; exact-firmware custom profile sets keep retry priority. Contradictory later probes revoke prior results before batch publication or another write attempt.

**Tech Stack:** Python 3.12+, Pydantic, pytest.

**Spec:** `docs/superpowers/specs/2026-11-20-rvs21-decimal-schedule-profile-design.md`

## Global Constraints

- Preserve exact controller/bus/destination matching and fail-closed behavior.
- Keep decimal IDs as canonical strings; never coerce them to floats.
- Only enable a profile after matching active `/JC` layout and compatible `/JQ` values.
- Do not add decimal HC2 IDs or scan parameter ranges.
- Keep line length <= 88 and all functions fully typed.

## Review Focus

- Integer-only profile regression: HC1, HC2, and DHW retain exact IDs.
- Firmware version is not a selection filter for table-backed profiles; exact identity and full active layout are required.
- Decimal DHW layout mismatch/incomplete response never enables the group.
- Same-ID and partially overlapping `/JC` responses revoke contradictory cached/batch proofs, including malformed responses.
- HC2 remains integer in both profiles; no decimal HC2 is inferred.
- Decimal IDs remain unchanged through reads and writes.

---

### Task 1: Add issue-backed profile regression tests and profile data

**Files:**
- Modify: `tests/test_standard_schedule_profiles.py`
- Modify: `src/bsblan/schedule_profiles.py`
- Modify: `tests/fixtures/rvs21_schedule_profile.json`

**Interfaces:** Existing `ScheduleProfile`, `ScheduleMappings`, and resolver APIs.

- [ ] Add failing tests for exact integer HC1/HC2/DHW mappings and decimal HC1/DHW plus integer HC2 mappings selected on different adapter versions.
- [ ] Add failing automatic discovery/read/write tests for the decimal DHW/HC1 IDs and integer HC2 IDs, using the French `/JC` weekday labels from issue #1668.
- [ ] Add/retain tests proving adapter firmware does not select a mapping, wrong bus/destination/controller never probes, wildcard-only marker-first selection prefers decimal markers, falls back to unique integer markers, retries on incomplete markers, exact/mixed custom registries keep retry priority, and multiple complete matches or wholly incomplete evidence fail closed.
- [ ] Test that same-ID/overlapping-ID layout contradictions, including malformed responses, invalidate in-flight writes and batch-discovery results; distinct destinations stay isolated.
- [ ] Run `uv run pytest --no-cov tests/test_standard_schedule_profiles.py` and verify the new expectations fail before implementation.
- [ ] Add the profile constants and set firmware version to `None` only for complete table-backed integer and decimal profiles. Keep BSB, destination 0, `RVS21.831F/127`, family 211, variant 127 exact. Map HC1/DHW decimal and HC2 integer; use exact English/French signatures. Treat `5.1.1-20260316232429` only as evidence provenance.
- [ ] Update the sanitized fixture with only profile provenance/IDs/labels/scope, not credentials or live program values.
- [ ] Rerun the focused test module and verify it passes.

### Task 2: Sync user-facing documentation and validate

**Files:**
- Modify: `docs/schedule-profiles.md`
- Modify: `docs/superpowers/plans/2026-11-20-auto-select-decimal-schedule-profile.md`

- [ ] Document the observed firmware versions as provenance only, the marker-first plus full-signature active-layout matching rule, supported IDs/group coverage, and the lack of decimal HC2 support.
- [ ] Run focused schedule tests:

  ```bash
  uv run pytest --no-cov tests/test_standard_schedule_profiles.py \
    tests/test_schedule_profiles.py tests/test_schedule_profile_integration.py \
    tests/test_set_heating_schedule.py tests/test_set_hot_water_schedule.py
  ```

- [ ] Run full tests: `uv run pytest --no-cov`.
- [ ] Run required checks: `uv run prek run --all-files`.
- [ ] Request a fresh Sol 6.2 review and update existing PR #1680 to close issue #1668 after review findings are resolved.
