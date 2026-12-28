# Default Schedule Layout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Controllers without a specific profile get readable and writable schedules from the common parameter layout.

**Architecture:** Generate ordinary `ScheduleProfile` objects (one per language and layout) at runtime and feed them into the existing marker-first resolver, so verification, revocation and write proofs are reused. Only the entry condition (`/JK` category, no matching specific profile) and the reported `source` are new.

**Tech Stack:** Python 3.12+, pydantic, pytest, uv.

**Spec:** `docs/superpowers/specs/2026-12-28-default-schedule-layout-design.md`

## Global Constraints

- IDs: HC1 `501`-`507` / `501`, `501.1`-`501.6`; HC2 `521`-`527` / `521`, `521.1`-`521.6`; DHW `561`-`567` / `561`, `561.1`-`561.6`.
- Order: manual mapping, matching specific profile, default. No fallback after a matching specific profile.
- Off when `schedule_default=False`, `schedule_profiles=()` or `schedule_table` is set.
- Requests stay sequential; `/JK=ALL` at most once per discovery.
- No issue or PR numbers in Python source or tests.
- Line length 88, type hints everywhere, 100% patch coverage.
- Finish every task with `uv run prek run --all-files` and `uv run pytest` green.

## Review Focus

- `/JI` reports PPS or no integer destination: default sends no `/JK` and enables nothing (Task 2).
- Controller identity is temporarily incomplete: `retry`, never default (Task 2).
- `/JK=ALL` is not an object or a category lacks `min`/`max`: malformed error, nothing enabled (Task 2).
- One week mixes languages: `incompatible`, no write (Task 2).
- Cached default mapping, then a contradicting `/JC` row: revoked, no `/JS` (Task 3).

---

### Task 1: Default layout declarations

**Files:**
- Create: `src/bsblan/_schedule_default.py`
- Test: `tests/test_schedule_default.py`

**Interfaces:**
- Produces:
  - `WEEKDAY_NAMES: dict[str, tuple[str, ...]]`
  - `DEFAULT_BASE_IDS: dict[tuple[ScheduleKind, int | None], int]` = `{("heating", 1): 501, ("heating", 2): 521, ("hot_water", None): 561}`
  - `default_profiles(bus: Literal["BSB", "LPB"], destination: int) -> tuple[ScheduleProfile, ...]`
  - `has_time_switch_category(response: dict[str, Any], base: int) -> bool`

- [ ] **Step 1: Failing tests**

```python
def test_default_profiles_cover_each_language_and_layout() -> None:
    built = default_profiles("BSB", 0)
    assert len(built) == 2 * len(WEEKDAY_NAMES) == 16
    decimal = next(p for p in built if p.id == "default-decimal-en")
    assert decimal.mappings.heating[2].tuesday == "521.1"
    assert dict(decimal.table_parameters)["521.1"] == "Tuesday"
    assert decimal.identity.firmware_version is None

def test_weekday_markers_are_unique_across_languages() -> None:
    tuesdays = [names[1] for names in WEEKDAY_NAMES.values()]
    assert len(set(tuesdays)) == len(tuesdays)

@pytest.mark.parametrize(("low", "high", "found"),
    [(501, 516, True), (501, 507, True), (501, 506, False), (500, 516, False)])
def test_category_must_start_at_base_and_cover_the_week(low, high, found) -> None:
    response = {"1": {"name": "x", "min": low, "max": high}}
    assert has_time_switch_category(response, 501) is found

def test_category_without_bounds_is_malformed() -> None:
    with pytest.raises(BSBLANMalformedResponseError):
        has_time_switch_category({"1": {"name": "x"}}, 501)
```

- [ ] **Step 2:** `uv run pytest --no-cov tests/test_schedule_default.py` fails on import.
- [ ] **Step 3: Implement.** `WEEKDAY_NAMES`, copied verbatim from BSB-LAN `f83a22d` (including the upstream spelling `Pétek`):

```python
WEEKDAY_NAMES = {
    "cs": ("Pondělí", "Úterý", "Středa", "Čtvrtek", "Pátek", "Sobota", "Neděle"),
    "de": ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"),
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
    "fr": ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"),
    "hu": ("Hétfő", "Kedd", "Szerda", "Csütörtök", "Pétek", "Szombat", "Vasárnap"),
    "it": ("Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"),
    "pl": ("Poniedziałek", "Wtorek", "Środa", "Czwartek", "Piątek", "Sobota", "Niedziela"),
    "ru": ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"),
}
```

Profile ids `default-{integer|decimal}-{lang}`; `evidence` = the spec path; identity `firmware_version=None`, `controller="default"`, `family=0`, `variant=0`, `table=f"default-{layout}-{lang}"`.

- [ ] **Step 4:** tests pass.
- [ ] **Step 5:** commit `feat: declare the default schedule layout`.

### Task 2: Resolver fallback and configuration

**Files:**
- Modify: `src/bsblan/_schedule_profiles.py` (`ScheduleProfileResolver.__init__`, `_identity`, `_resolve`, `_TableProbeCache`)
- Modify: `src/bsblan/schedule_profiles.py` (`ScheduleAvailability.source`)
- Modify: `src/bsblan/bsblan.py` (`BSBLANConfig`, resolver construction)
- Test: `tests/test_schedule_default.py`

**Interfaces:**
- Consumes: everything from Task 1.
- Produces:
  - `BSBLANConfig.schedule_default: bool = True`
  - `ScheduleProfileResolver(..., default: bool = False)`
  - `ScheduleAvailability.source: Literal["manual", "profile", "default"] | None`
  - reason `"category_missing"` with status `"incompatible"`

Rules the implementation must follow:
- The client passes `default = schedule_default and bool(schedule_profiles) and schedule_table is None`.
- With `default`, `_identity` does not stop at `table_unknown`, and unsupported controller fields yield an identity with `controller`/`family`/`variant` = `None` (bus and destination kept, so revocation still works). `identity_incomplete` stays `retry`.
- Fall back only when `_matching_candidates` returns `"profile_unknown"`. `"mapping_unknown"` means a specific profile matched.
- `/JK=ALL` goes through `_checked_request`, cached in `_TableProbeCache.categories` for one `resolve_many`.
- Fallback resolutions report `source="default"`.

- [ ] **Step 1: Failing tests.** Build the client with a mocked `_request` that answers by `base_path` / `Parameter`, as a small fake device in the test module (`fake_device(rows: dict[str, str], values, categories)`), and assert:

| Test | Setup | Assert |
| --- | --- | --- |
| `test_unknown_controller_uses_default` | other controller, German integer rows | three groups `enabled`, `source == "default"`, one `/JK=ALL` |
| `test_default_prefers_decimal` | integer and decimal rows, HC1, HC2, DHW | snapshot Tuesday IDs `501.1`, `521.1`, `561.1` |
| `test_missing_category_disables_only_that_group` | no category at 521 | HC2 `category_missing`; HC1, DHW enabled |
| `test_mixed_languages_are_rejected` | English rows, German Friday | `incompatible` |
| `test_unreadable_controller_fields_still_allow_default` | `6224` error 7 | enabled |
| `test_incomplete_identity_never_falls_back` | `6225` missing | `retry`, no `/JK` |
| `test_matching_specific_profile_never_falls_back` | RVS21 identity, wrong layout | `source != "default"`, no `/JK` |
| `test_default_is_off` (parametrized) | `schedule_default=False`, `schedule_profiles=()`, `schedule_table="x"` | no `/JK`, nothing enabled |
| `test_unsupported_bus_sends_no_category_request` | PPS; `busdest=None` | no `/JK` |
| `test_malformed_category_response_raises` | `/JK` returns a list; category without `max` | `BSBLANMalformedResponseError` |

- [ ] **Step 2:** tests fail.
- [ ] **Step 3: Implement** per the rules above.
- [ ] **Step 4:** tests pass; run the full suite. Existing tests that expected `profile_unknown` through a client with a non-empty registry get `schedule_default=False` only where they test something else than the fallback.
- [ ] **Step 5:** commit `feat: fall back to the default schedule layout`.

### Task 3: Write protection for default mappings

**Files:**
- Modify: `src/bsblan/_schedules.py` (both `source == "profile"` checks)
- Test: `tests/test_schedule_default.py`

**Interfaces:**
- Produces: `_AUTOMATIC_SOURCES = frozenset({"profile", "default"})`; `automatic = resolution.availability.source in _AUTOMATIC_SOURCES`.

- [ ] **Step 1: Failing tests**
  - `test_default_write_reprobes_before_writing`: after a read, a write repeats `/JI`, `/JK=ALL` and `/JC` before `/JS`.
  - `test_default_write_stops_on_changed_row`: second `/JC` renames Monday; raises, no `/JS`.
  - `test_default_permission_fallback_validates_layout`: `buswritable=0`, permission `/JC` renames the row; raises `BSBLANScheduleProbeError`, no `/JS`.
  - `test_default_permission_fallback_allows_matching_row`: same with a matching row; `/JS` is sent.
  - `test_contradicting_row_revokes_cached_default`: cached HC1, then a manual HC2 permission probe renames a shared ID; next HC1 read re-probes.
- [ ] **Step 2:** tests fail (permission fallback and revocation).
- [ ] **Step 3: Implement** the helper set.
- [ ] **Step 4:** tests pass.
- [ ] **Step 5:** commit `fix: protect default schedule writes like profile writes`.

### Task 4: Documentation and live verification

**Files:**
- Modify: `README.md`, `docs/getting-started.md`, `docs/api/client.md`, `docs/schedule-profiles.md`, `docs/schedule-migration.md`

- [ ] **Step 1:** Replace every "never receive guessed IDs" statement (`rg -n -i 'guess' README.md docs`) and document: the layout, the order, `source="default"`, `schedule_default=False`, manual `schedule_mappings` as the remedy, and that names and categories do not prove which function a program drives.
- [ ] **Step 2:** commit `docs: describe the default schedule layout`.
- [ ] **Step 3: Live test** on the owner's controller, script in `.superpowers/live-test/` (untracked). Force the default with one non-matching custom profile. Back up HC1 and HC2 first; discovery must report `source="default"`; move one end time by 10 minutes on a day three days ahead, read back, restore, compare all seven days. Stop at the first unexpected result.
