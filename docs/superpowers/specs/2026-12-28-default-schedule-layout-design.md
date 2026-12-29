# Default schedule layout for unknown controllers

## Intent

Most installations use the common time-switch parameters. Controllers without a
specific profile should get working schedules (read and write) without
configuration.

## Approaches

1. Default is read-only; users map parameters themselves to write. Safest, least
   useful.
2. Default writes after one opt-in setting.
3. Default reads and writes directly. **Chosen by the owner**, accepting that a
   controller whose program is routed differently can have the wrong program
   changed without notice.

## Layout

| Group | Integer | Decimal                | Category range starts at |
| ----- | ------- | ---------------------- | ------------------------ |
| HC1   | 501-507 | 501, 501.1-501.6       | 501                      |
| HC2   | 521-527 | 521, 521.1-521.6       | 521                      |
| DHW   | 561-567 | 561, 561.1-561.6       | 561                      |

## Rules

Order: manual `schedule_mappings`, then a specific profile matching the device
identity, then the default. A matching specific profile that fails, is ambiguous
or is incomplete never falls back to the default.

The default ignores controller, family and variant. It needs a BSB or LPB bus and
an integer destination. Each group is enabled on its own, only when:

- `/JK=ALL` (once per discovery) has a time-switch category for the destination
  (`dev_id`) starting at the
  group's base ID and reaching at least base.6 (bounds may be decimal; `/JC`
  checks each day); category names are not compared,
  because they are translated;
- all seven `/JC` rows are error-free TIMEPROG parameters for the destination;
- their names are Monday to Sunday, in order, in one BSB-LAN language;
- all seven `/JQ` values are active, parsable time programs.

Decimal is tried first (Tuesday marker `501.1` / `521.1` / `561.1`), then integer, as for
the built-in profiles. A missing or incomplete answer means retry, not guess.

## Behaviour

- On by default. `schedule_default=False`, `schedule_profiles=()` or a
  `schedule_table` assertion turns it off.
- `ScheduleAvailability.source` is `"default"`, so a consumer such as Home
  Assistant can show it.
- Default mappings get exactly the same write protection as profile mappings:
  fresh probe before writing, permission checks, revocation on contradicting
  rows. Every existing `source == "profile"` check must cover `"default"`.
- Requests stay sequential.
- Documentation that says unknown installations never receive guessed IDs is
  updated.

## Non-goals

No scan for other parameter ranges, no HC3 or program 5. Users
with another layout use `schedule_mappings`, which already exists.

## Evidence and limits

- Decimal HC2 has not been observed on any device; it follows the HC1 and DHW
  pattern at the owner's request. The built-in profiles are unchanged.
- Weekday names: `ENUM_WEEKDAY_*` in BSB-LAN's language files (checked at
  `f83a22d`). Languages without them are not recognised.
- Time-switch categories were observed on one real controller.
- The stock `BSB_LAN_defs.h` appears not to define 501-567; they come from
  device-specific definitions. Without those the default finds nothing.
- Neither names nor categories prove which physical function a program drives.

## Verification

Mocked tests for each rule and failure path, then a live test that forces the
default path on the owner's controller: discovery, and a 10-minute change and
restore on one HC1 and one HC2 day.
