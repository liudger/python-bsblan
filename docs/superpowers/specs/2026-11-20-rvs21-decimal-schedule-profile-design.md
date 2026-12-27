# RVS21 integer and decimal schedule profiles

## Intent

Automatically read and write supported weekly schedules on the verified RVS21
installations without forcing users to enter weekday IDs. The immediate reported
need is decimal weekday IDs for HC1 and DHW on BSB-LAN `5.1.1-20260316232429`.

## Scope

- Select integer vs decimal mappings from the active table, not the BSB-LAN
  adapter firmware version.
- Include integer weekday mappings for HC1 (`501`–`507`), HC2 (`521`–`527`) and
  DHW (`561`–`567`).
- Include a decimal profile for HC1 and DHW on BSB, destination 0, controller
  `RVS21.831F/127`, family 211, variant 127. The reporter observed this layout on
  BSB-LAN `5.1.1-20260316232429`; that version is provenance, not a match filter.
- In that decimal profile, HC1 uses `501`, `501.1`–`501.6`; DHW uses `561`,
  `561.1`–`561.6`; HC2 remains integer (`521`–`527`).
- Keep profile declarations group-keyed so decimal HC1/DHW are independently
  certifiable and future circuit/group mappings can be added without changing the
  resolver API.
- Require marker-first selection for overlapping firmware-wildcard candidates:
  probe each candidate's Tuesday marker in one `/JC` request (unique decimal IDs
  before integer IDs), then verify only the selected profile's complete seven-day
  `/JC` weekday-name/TIMEPROG type/destination signature plus compatible `/JQ`
  values. If selected full-signature verification fails, do not fall back to
  another profile. Ambiguous, missing, or malformed evidence remains
  disabled/retryable. No writes occur during discovery.
- No decimal HC2 mapping is included.

## Evidence

Issue #1668 comment `7044555252` supplies adapter version as provenance,
destination, controller/family/variant identity, decimal HC1 source rows, French
weekday labels, and HC1 `/JC` and `/JQ` observations. The repository owner
separately confirmed BSB as the bus type. The issue body supplies the corresponding
decimal DHW source rows but no DHW `/JC` or `/JQ` observations; runtime `/JC` checks
must verify that active layout before use. HC2 uses the requested integer IDs, but
the issue reporter supplied no HC2 rows or observations; runtime layout/value
checks gate that group. A profile may omit its firmware-version match only when it
declares complete per-parameter table signatures.

## Approaches

1. Match exact controller/bus/destination identity, use Tuesday marker-first
   selection for overlapping wildcard candidates, then confirm the selected
   profile with complete active `/JC` signatures and compatible `/JQ` values.
   Firmware is provenance only for table-backed built-ins. Revalidate earlier
   group results when later probes contradict any overlapping declared rows.
   This is selected.
2. Infer ID formats from firmware or scan parameter ranges. Rejected because it
   can guess weekday roles and misclassify installations whose active table differs
   from the adapter build.
3. Choose mappings without complete layout evidence. Rejected. Multiple complete
   matches remain ambiguous. A unique complete match may win over an incomplete
   alternate only when every candidate is firmware-independent and has a complete
   table signature; custom exact-firmware registries retain retry priority.

## Validation

Tests must prove exact mappings and identities, active-layout selection across
adapter versions, Tuesday marker-first selection with decimal preference and
integer fallback, HC2 integer marker support, exact decimal IDs in reads/writes,
fail-closed handling for wrong/incomplete markers/layouts, and write-proof
invalidation when a later same-ID or overlapping-ID probe contradicts prior
evidence (including malformed rows). Batch discovery must not cache a group
invalidated by a later group probe.
Update profile documentation and the sanitized evidence fixture. Run focused tests,
the full test suite, `uv run prek run --all-files`, then request a fresh Sol 6.2
review.
