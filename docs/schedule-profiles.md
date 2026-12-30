# Schedule profiles and the default layout

Schedule setup can use a profile instead of entering seven weekday IDs for every
heating/DHW group. **Profiles establish weekday meaning; runtime probes only
check compatibility.** Matching names, firmware versions or seven readable
TIMEPROG parameters are not evidence of weekday assignments. The one exception
is the [default layout](#default-layout), which is an assumption and is reported
as such.

## Current support and defaults

`STANDARD_SCHEDULE_PROFILES` currently includes two narrowly scoped entries:

- [Verified RVS21 integer profile](#verified-rvs21-profile)
- [Decimal RVS21 profile](#decimal-rvs21-profile)

Matching installations can enable HC1, HC2 and DHW without manual weekday
mappings or a `schedule_table` option. Other installations use the
[default layout](#default-layout) where its checks pass. Use
`schedule_profiles=()` to disable all automatic selection.

## Default layout

Selection order per group: manual `schedule_mappings`, then a specific profile
matching the device identity, then the default. A matching specific profile that
fails, is ambiguous or is incomplete never falls back.

| Group | Integer IDs | Decimal IDs      | Category starts at |
| ----- | ----------- | ---------------- | ------------------ |
| HC1   | 501-507     | 501, 501.1-501.6 | 501                |
| HC2   | 521-527     | 521, 521.1-521.6 | 521                |
| DHW   | 561-567     | 561, 561.1-561.6 | 561                |

The default ignores controller, family and variant. It needs a BSB or LPB bus and
enables each group only when `/JK=ALL` has a category for that destination
(`dev_id`), starting at the base ID and
large enough for a week, all seven `/JC` rows are TIMEPROG parameters for the
destination, their names are Monday to Sunday in one BSB-LAN language, and all
seven `/JQ` values are usable time programs. Decimal is tried first. Recognised
day names are Czech, German, English, French, Hungarian, Italian, Polish and
Russian; BSB-LAN languages without their own names show German or English.

Such groups report `source="default"`. Reads and writes are enabled, with the
same fresh probes and permission checks as profile mappings.

On LPB systems with several devices, BSB-LAN's category listing may not carry
the target's own `dev_id` (for example with identical controllers); the default
then stays off and you need `schedule_mappings`.

**Limitations:** names and categories do not prove which physical function a
program drives, so an installation that routes a program differently can have the
wrong program changed. Decimal HC2 has not been observed on any device. BSB-LAN
needs device-specific parameter definitions that include these IDs.

**A custom `schedule_profiles` registry does not limit which installations can
use schedules:** others still get the default. To allow only your own profiles,
set `schedule_default=False`:

```python
config = BSBLANConfig(
    host="YOUR_BSBLAN_IP",
    schedule_profiles=my_profiles,
    schedule_default=False,
)
```

`schedule_profiles=()` and a `schedule_table` assertion also turn the default off.
To use another layout, set `schedule_mappings`. The sections below that require an
exact identity or an independently verified weekday assignment describe profiles,
not the default. An adapter without `/JK` reports `category_unsupported`.

Verified deployments can supply `BSBLANConfig.schedule_profiles`. Each immutable
`ScheduleProfile` records an ID, an evidence reference, an exact
`ScheduleProfileIdentity` and circuit-keyed `ScheduleMappings`. Supplying a
profile asserts its evidence; the library cannot independently certify an
arbitrary evidence string. Existing `schedule_mappings` remain explicit manual
overrides and take precedence **per group**, without automatic probes.

## Verified RVS21 profile

Profile ID: `rvs21-211-127-integer-20251124` (date identifies the evidence build,
not a firmware-version selection rule).

- Controller: `RVS21.831F/127`, family **211**, variant **127**.
- Bus/destination: **BSB**, destination **0**.
- Provenance build observed during evidence collection: **`5.0.82-20251124154226`**.
- HC1: Monday–Sunday **501–507**.
- HC2: Monday–Sunday **521–527**.
- DHW: Monday–Sunday **561–567**.
- Other buses/destinations/controllers/variants or non-matching table layouts are not certified by this entry.

The installation owner confirmed the firmware project's provenance. Its current,
backup and newer custom definition files agree on the documented HC1 and DHW
weekday-to-command rows. The backup source SHA256 is
`c970902ed43ea84ba1f8a1dfcce896b1067805f71c10e45b830c0789dd1847f6`. The
sanitized `tests/fixtures/rvs21_schedule_profile.json` records source command IDs,
roles and observed scope without credentials, addresses or current programs. An
authorized live test on 2026-11-17 selected this profile with the default registry
and no manual mapping/table assertion, then changed and restored one HC1 day.
Fresh readback verified all seven parsed and raw day values were restored, with
thermostat settings unchanged. DHW discovery/reads were verified; DHW was not
modified. HC2 integer IDs (`521`–`527`) are included as requested, but the library
enables HC2 only after fresh `/JC` confirms its weekday labels, TIMEPROG type and
destination and `/JQ` confirms compatible values. A later live test on the integer
layout changed one HC1 and one HC2 day, read them back and restored all seven days
of both circuits; HC2 was present but not in use. No private program values or
credentials are recorded in fixtures.
The firmware version-header commit is **not** a checksum of the untracked custom
table; no such claim is made.

This supports the observed older build without requiring a firmware upgrade. It
does not broadly certify firmware 5.x or all RVS21 installations.

## Decimal RVS21 profile

Profile ID: `rvs21-211-127-decimal`.

- Controller: `RVS21.831F/127`, family **211**, variant **127**.
- Bus/destination: **BSB**, destination **0**.
- Provenance build observed during evidence collection: **`5.1.1-20260316232429`**.
- HC1: Monday–Sunday **501**, **501.1–501.6**.
- HC2: Monday–Sunday **521–527** (integer IDs).
- DHW: Monday–Sunday **561**, **561.1–561.6**.
- **No decimal HC2 mapping is certified.**

The reporter's response at
[#1668](https://github.com/liudger/python-bsblan/issues/1668#issuecomment-7044555252)
provides the adapter version, destination, controller/family/variant identity,
HC1 decimal definitions, French weekday labels, and HC1 `/JC`/`/JQ` observations.
Wildcard candidate selection now starts with Tuesday markers: HC1 probes
`501.1,502`, DHW probes `561.1,562`, and HC2 probes integer-only `522`.
The repository owner separately confirmed BSB as the bus type. The issue body
provides decimal DHW source rows, but no DHW `/JC` or `/JQ` response. HC2 integer
IDs are an owner-requested extension; the reporter supplied no HC2 rows or live
observations. The sanitized fixture keeps these facts distinct. The runtime
resolver requires exact `/JC` weekday labels, TIMEPROG metadata, destination
checks and compatible `/JQ` values before enabling any group.

## Installation identity

An automatic profile matches bus/destination/controller/family/variant/table exactly.
`firmware_version` matches exactly only when a profile declares a string value; when
`firmware_version` is `None`, it is an explicit wildcard gated by a complete
`table_parameters` signature.

| Identity field     | Source                                                                  |
| ------------------ | ----------------------------------------------------------------------- |
| `firmware_version` | Fresh `/JI` adapter version (exact when declared, wildcard when `None`) |
| `bus`              | Fresh `/JI`, explicitly `BSB` or `LPB`                                  |
| `destination`      | Fresh `/JI` `busdest`                                                   |
| `controller`       | Raw parameter `6224`, error-free STRING (7)                             |
| `family`           | Raw parameter `6225`, error-free PLAIN_NUMBER (0), integer              |
| `variant`          | Raw parameter `6226`, error-free PLAIN_NUMBER (0), integer              |
| `table`            | Source-backed layout match, or explicit `schedule_table` assertion      |

The raw `/JI` `busdest` must be an integer: booleans, floating-point values and
numeric strings are rejected before device-model coercion can turn them into a
supported destination. Malformed device metadata raises
`BSBLANMalformedResponseError` and invalidates automatic mapping trust without
publishing the invalid identity. Missing/null destinations remain unspecified,
not destination zero, and cannot activate a profile.

**The API does not expose a cryptographic identity/checksum of the full active
table.** Firmware alone is not a substitute. Profiles may declare immutable
`table_parameters`: (parameter ID, expected name) pairs covering every mapped ID
exactly once. For matching wildcard candidates, the resolver first probes each
candidate's Tuesday marker row in one `/JC` request (unique decimal IDs before
integer IDs), validates name/type/destination, and chooses one candidate. It
then verifies the selected profile's complete seven-day `/JC` signature and
requires exact integer TIMEPROG type 9, exact integer destination, and
compatible `/JQ` values before enabling reads/writes. If the selected full
signature fails, discovery does not fall back to another candidate.

Profiles without a declared layout still require an independently verified
`BSBLANConfig.schedule_table` assertion; otherwise they return `table_unknown`
without network probes, unless the default is on (it is by default): then
identity is read and non-matching installations are probed for the default. An explicit incompatible table assertion is never silently
overridden by automatic selection. Declared layouts are checked even when an
explicit matching assertion exists.

A signature recognizes a supported interface, not arbitrary/custom firmware
semantics. A custom table that changes bus command meanings while retaining the
same names/types/IDs cannot be distinguished by this API. Reconfirm after such
changes; recreate the client when changing configured profiles/table assertions.

Missing identity responses and temporary device errors request retries. Unknown
or unsupported identity facts cannot match. When multiple matching candidates for a
group are firmware-independent (`firmware_version=None`), selection first compares
their Tuesday markers: a matching decimal marker has priority, with integer markers
as fallback only when no decimal marker matches. Multiple matches in the highest-
priority marker tier are ambiguous before full-layout probes. A unique marker choice
still requires its complete seven-day active-table signature and compatible `/JQ`
values; newly observed rows that change that marker choice invalidate the mapping.
Outside this marker-first wildcard path, one complete active-layout match may win
over incomplete alternates. If any matching candidate requires an exact firmware
version, an incomplete probe takes retry priority—even if another candidate matches
or multiple candidates match. With no matches and only conclusive probes, the group
is incompatible. Profiles sharing an identity may certify disjoint groups without
ambiguity.

## Discover and use schedules

For a supported installation, no weekday configuration is required:

```python
from bsblan import BSBLAN, BSBLANConfig

config = BSBLANConfig(host="YOUR_BSBLAN_IP")

async with BSBLAN(config) as client:
    for group in await client.discover_schedules():
        print(group.kind, group.circuit, group.status, group.reason)
        if group.enabled and group.kind == "heating":
            snapshot = await client.heating_schedule(circuit=group.circuit)
```

`discover_schedules()` returns HC1, HC2 and DHW availability in that order. It
reuses previously validated automatic groups. For uncached groups, it reads
identity once. When multiple wildcard candidates match one group, it performs
one marker `/JC` probe for Tuesday IDs (decimal before integer), then validates
only the selected profile's full seven-day `/JC` layout and `/JQ` values. For
the default it also reads `/JK=ALL` once per discovery and probes the fixed
default IDs. Discovery never writes, scans other IDs or resets a program.
Groups absent from a matching profile remain disabled.
Manual groups are reported enabled without fetching or probing their mappings.
Known PPS metadata disables all schedule groups, including manual overrides.

A probe requires seven error-free, active text values with exact integer
`dataType=9` (TIMEPROG). It does not interpret descriptions or infer weekday roles.
Unsupported interval text (for example `06:00-24:00`) can pass compatibility while
remaining `unparsed` in a subsequent `ScheduleSnapshot`: codec support and mapping
compatibility are separate questions.

Existing readers and setters automatically perform resolution when their group
has no manual override. A first automatic read reuses probe data as its fresh
snapshot. Later reads reuse the validated mapping but still read all seven fresh
values, without repeating `/JI` or controller identity requests. Every automatic
setter performs a **fresh identity match and compatibility preflight**, even when
the mapping is cached, before normal sequential-write safety checks.

### Cache lifetime and explicit refresh

Only successful mappings/availability are cached in memory for the client
lifetime. No schedule values, negative outcomes or diagnostic candidates are
cached. Fresh layout/value permission proofs are not stored in the mapping cache.
There is no TTL or background refresh. Cached reads still check the
captured target and observed adapter/bus fingerprint, and verify compatibility of
the fresh values they receive. Incomplete/incompatible/malformed automatic reads
discard trust; later attempts can retry discovery rather than using stale proof.

- `await client.discover_schedules(refresh=True)` clears cached automatic trust
  **before** fresh discovery. A failed refresh never restores an old proof.
- `client.invalidate_schedule_profiles()` clears trust synchronously, with no
  network requests. Use it when reconnecting or when the consumer knows the
  installation changed. Discovery can then be scheduled for a quiet time.
- Observed adapter/bus metadata changes and exhausted transport connection
  failures also discard trust. Manual overrides are unaffected by cache clearing.
- A new client is required to change configured profiles, mappings or the asserted
  active table. The cache cannot detect unreported remote controller/table
  changes; arrange explicit refresh/invalidation when appropriate.

Profile resolution, discovery and diagnostic probes share an asyncio lock.
Concurrent successful first-use resolution is shared instead of duplicating
identity/probe requests. Cancellation or explicit invalidation during an await
cannot publish stale/partial trust. The lock does **not** serialize ordinary
climate polling or all physical bus traffic.

## Home Assistant: timing discovery on a slow bus

Nothing probes schedules at import, client construction or ordinary
initialization. HA controls when to call discovery. Avoid calling schedule readers
or setters before the intended discovery window: an uncached automatic operation
would trigger lazy discovery immediately.

Recommended integration lifecycle (guidance, not HA code shipped by this library):

```text
Initial climate reads complete
    -> schedule a background callback at least 15 seconds later
    -> coordinate with the polling/request queue so discovery does not overlap
    -> await client.discover_schedules()
    -> expose compatible groups; retry pending groups later
```

Do not wait for this delay inside integration setup or the initial coordinator
refresh. On initial HA boot, account for startup completion; on integration reload
when HA is already running, schedule after that entry's initial reads. Cancel any
pending callback/task on entry unload. Retry temporary failures later without a
wrong-mapping repair. A 15-second delay alone is not proof of an idle bus. Each
`BSBLAN` client serializes its HTTP requests and schedule operations, but other
clients or integrations can still produce traffic on the same physical bus.

For the built-in RVS21 registry, a full uncached discovery reads three
controller identity parameters, then for a group with multiple wildcard profiles
probes their Tuesday marker IDs together in one `/JC` request and verifies the
selected profile's full seven-day layout in another `/JC` request. HC2 uses one
integer marker ID. The selected profile's values are then checked with `/JQ`;
across three groups this can read up to 21 weekday values. Only consecutive
identical `/JC` ID-tuple requests are shared; a later intervening probe forces a
fresh request. Custom profile registries can require more layout probes. Batching
into a few HTTP requests does not eliminate the underlying bus load. Once
discovery succeeds, normal reads no longer repeat the identity work. Call
invalidation rather than eager discovery on reconnect if the consumer needs to
defer that traffic again.

## Decimal DHW candidate and diagnostic probe

The [issue report](https://github.com/liudger/python-bsblan/issues/1668) and
[reporter response](https://github.com/liudger/python-bsblan/issues/1668#issuecomment-7044555252)
confirm decimal weekday definitions for family **211**, variant **127**. The
reporter provides BSB-LAN `5.1.1-20260316232429`, destination 0, controller
`RVS21.831F/127`, French weekday labels, and active HC1 `/JC` and `/JQ` responses.
The repository owner separately confirmed the BSB bus type.
The issue body supplies the corresponding DHW source rows. The built-in profile
uses decimal HC1 and DHW IDs, and integer HC2 IDs, only for this exact controller/bus/destination scope and matching table layout; fresh
`/JC` and `/JQ` checks still gate each group. No decimal HC2 mapping is included.
Other installations or non-matching active layouts remain unsupported by this profile.

```python
result = await client.probe_schedule_candidate("rvs21_211_127_dhw_decimal")
print(result.status)  # compatible / incompatible / retry
print(result.incompatible_parameters, result.retry_parameters)
print(result.enabled, result.requires_confirmation)  # always False, True
```

This explicit call refreshes `/JI` to require BSB/LPB, then performs one `/JQ`
request for exactly `561,561.1,561.2,561.3,561.4,561.5,561.6`. It never writes,
reads controller identity parameters, scans ranges, enables groups or promotes a
candidate into the validated-profile cache. Unknown candidate names fail locally;
known PPS is rejected before network requests. Transport/auth/malformed failures
keep their exceptions; missing/inactive/transient parameters produce retry advice.
The built-in decimal profile's documented BSB scope comes from the repository
owner's separate confirmation, not from this candidate probe or issue metadata.

A default profile failure or timeout does **not** automatically run this probe.
HA can offer it as a bounded diagnostic action for other candidate devices. Even
a `compatible` result remains diagnostic only and never enables a group or
populates the profile cache. Explicit mappings preserve decimal IDs on both reads
and writes, including Tuesday `561.1` and Sunday `561.6`; they do not fall back to
`562`/`567`.

## Home Assistant: repairs versus retries

| Status         | Meaning                                                        | Consumer action                                  |
| -------------- | -------------------------------------------------------------- | ------------------------------------------------ |
| `enabled`      | Manual override, compatible profile or default layout          | Enable that group                                |
| `unknown`      | Missing evidence/profile, ambiguity or unsupported identity    | Disable; offer repair/manual override            |
| `incompatible` | Wrong type or layout, unsupported ID, or a default check fails | Disable; offer repair/manual override            |
| `retry`        | Missing/inactive values or possibly transient device errors    | Keep pending; retry, **no wrong-mapping repair** |

`ScheduleAvailability` exposes `enabled`, `repair_required`, `retry_required`,
`reason`, `source` (`manual`/`profile`/`default`) and `profile_id`. Availability is not proof
that all intervals can be edited, the parameter permits writes, or a later write
succeeded.

Default-specific `incompatible` reasons are `category_missing` (no time-switch
category for this destination), `category_unsupported` (the adapter has no `/JK`),
`table_incompatible` (names, type or destination differ) and
`probe_incompatible` (a value is not a usable time program).

### Parameter permissions versus gateway defaults

BSB-LAN uses `readwrite=0` for readable/writable parameters, `1` for read-only,
and `2` for write-only. These are permission codes, not boolean writable flags.
`EntityInfo.read_write_permission` returns `True`, `False`, or `None` when the
flags are absent; model default zeros do not constitute permission evidence.
Legacy `readonly=0` is also affirmative; contradictory or malformed flags never
grant permission. Permission fields require integer values, not strings/booleans.

The `/JI` `buswritable` indicator is derived from default settings. On BSB/LPB,
active-table parameters can still be writable when it is zero. Schedule writers
therefore require explicit per-parameter read/write proof in that case, reusing
fresh automatic-probe metadata or reading `/JC` for the exact populated IDs.
Automatic profiles with only a `schedule_table` assertion and no
`table_parameters` have no declared layout to compare against that fallback
response; if fresh `/JQ` values omit permission flags, the automatic write fails
closed. Declare a complete seven-day signature or configure a caller-confirmed
manual mapping to avoid this restriction. Every populated day is checked before
the first `/JS`. Fresh `/JC` layout and
`/JQ` value permissions are combined: an explicit denial from either response
wins, even when the other omits flags or permits writes and gateway defaults are
enabled. Complete update validation, no-op rejection and interval encoding happen
locally before automatic discovery or any other update I/O.

Each actual schedule write attempt, including backoff retries, rechecks the
captured target, cached installation metadata and permission proof; automatic
mappings additionally recheck their profile generation/layout scope. A revoked
proof aborts before the retry rebuilds its destination. Normal unchanged-target
retries remain bounded and supported. Attempt guards are task/client-local and
are unwound on failures and cancellation, so unrelated reads are unaffected.
Caller-confirmed mappings with enabled defaults retain their existing request
pattern; the device still controls write acceptance. PPS schedules remain
unsupported, and PPS thermostat writes retain the gateway-wide enable check.
These checks never invert the meaning of `/JI` or override read-only parameters.

For upstream flag definitions and default-versus-individual evaluation, see
[BSB-LAN definitions](https://github.com/fredlcore/BSB-LAN/blob/0a53c30ba499ba7ac14273fd4f56b2bf143e50df/BSB_LAN/BSB_LAN_defs.h#L71-L79)
and [parameter permission evaluation](https://github.com/fredlcore/BSB-LAN/blob/0a53c30ba499ba7ac14273fd4f56b2bf143e50df/BSB_LAN/BSB_LAN.ino#L1282-L1293).

Connection, authentication and malformed-response exceptions propagate unchanged;
they do **not** become mapping repairs. Existing HTTP retries still apply. The
consumer owns later retry scheduling and should distinguish authentication
problems from temporary connectivity. There is no permanent negative cache.
Incomplete data takes precedence over mismatches in a partially returned probe.

Schedule operations raise `BSBLANScheduleMappingError` for unknown/incompatible
mappings. Inconclusive probes instead raise **`BSBLANScheduleProbeError`**, with
`kind`, `circuit` and `reason`; retry these rather than opening a wrong-mapping
repair. HA owns rendering repairs and collecting manual overrides; this library
does not call HA APIs. After an override, recreate the client.

Host, port or passkey changes invalidate the captured target. Cached adapter/bus
metadata changes during automatic probes, between sequential writes or during
retry backoff also stop the operation. These guards are not a concurrent-reconfiguration API or proof
against unreported remote controller/table changes.

## Adding a standard profile

Before adding an entry to `STANDARD_SCHEDULE_PROFILES`:

1. Record exact controller identification/family/variant, BSB/LPB destination,
   adapter build and the **active** table/configuration. Link a stable source
   revision or fixture; redact credentials and unnecessary personal data.
2. Establish every weekday assignment independently using the controller display,
   controller documentation and confirmed active table. A source table alone does
   not prove it is active. Do not copy the synthetic test profiles.
3. Query the real device read-only with `examples/fetch_param.py`: capture raw
   identity and all proposed weekday IDs, including `/JC` structures as needed.
   Verify exact response keys, availability and TIMEPROG types. Do not use the
   `--write` mode of `examples/control.py` to gather evidence. That example is
   read-only by default and offers best-effort write/readback/restore demos only
   after explicit opt-in; see [reversible controls](getting-started.md#reversible-control-example).
4. Store the evidence reference in the profile and document its supported scope.
   Include only independently confirmed groups; HC1 support does not imply HC2
   or DHW support. Do not guess missing mappings or broaden firmware/table scope.
5. Add matching/mismatch and compatibility tests, plus sanitized evidence
   fixtures. Run full pytest and `uv run prek run --all-files`.

The first verified profile is deliberately narrow. Further profiles need the same
source provenance and active-layout evidence; readable values or a matching
firmware string alone are not sufficient.
