# Country profiles

MyGarage adapts a few national things to where a vehicle lives: the name and
cadence of its periodic technical inspection, the fuel names on the pump, the
tax types, the low-emission-zone scheme, the insurance vocabulary and the open
data sources it can read. That knowledge is **data, not code**: one JSON file
per country under `backend/app/data/country_profiles/`, loaded and validated
once at startup and served read-only to the frontend.

## How a country is chosen

The country whose rules apply to a vehicle is resolved in this order, on the
backend (`country_profile_service.resolve_country`) and the frontend
(`useResolvedCountry`) alike:

1. the vehicle's **registration country** (Vehicle → Basic information): a
   cross-border household registers a car abroad;
2. the person's own **country** (Quick Settings);
3. the instance's **default country** (Settings → System, admins);
4. none: today's behaviour, no national rule, US-oriented defaults.

A country is a setting, never a fork: it drives defaults and labels, and it
never hides a feature.

## Which file a country reads

- A code with its own file reads it: `FR.json`, `LU.json`, `DE.json`,
  `BE.json`, `IT.json`, `NL.json`, `ES.json`, `PT.json`.
- A member state of the European Union without a file reads the **`EU.json`
  baseline**: EU law harmonises the registration certificate (Directive
  1999/37/EC), the fuel labels (EN 16942) and the minimum roadworthiness
  cadence (Directive 2014/45/EU), so the baseline is a sensible default.
- Any other code has no profile. The code is still stored and shown; it just
  drives no national rule.

`GET /api/country-profiles` lists the shipped profiles and
`GET /api/country-profiles/{code}` returns the one a code resolves to (the
`EU` baseline answers for a member state without a file; 404 otherwise).

## The file

Every national file starts with `"extends": "EU"`. A section the file restates
**replaces** the baseline's section wholesale (there is no deep merge), so the
file reads as what applies in that country, not as a diff. `sources` are
concatenated instead: the baseline's citations come first, then the country's.

| Section | What it holds |
|---|---|
| `names` | Proper names shown as-is in every UI language: `inspection`, `registration_certificate`, `lez`… |
| `currency` | ISO 4217 code |
| `inspection` | `name`, `lead_window_months` or `lead_window_days` (how early the test may be done, counted in calendar months or days), `retest_window_months` or `retest_window_days` (the re-test window after a failed test: 1 to 3 calendar months, or 1 to 120 days), `retest_from` (`newest_failure` or `first_failure`, which failure the re-test counts from), `cycle_start` (`test_date`, `carry_over` or `anniversary`; the last two need a lead window), `age_on` (`test_date`, or `cycle_start` with `carry_over`), the `carry_over` flags `first_test_carries_over`, `first_cycle_on_grid` and `early_test_keeps_expiry`, and `schedules` |
| `fuel` | `octane_scale` (`RON` or `AKI`), `diesel_dyed_distinction` (US clear vs dyed diesel), `grades` (pump names mapped to EN 16942 labels, see below) |
| `taxes` | `types` in the order the form offers them, `names` for the national proper names |
| `lez` | low-emission-zone `scheme` (`critair`, `umweltplakette`, `lez_registration`, `ztl`, `dgt_label`), `name`, `url` |
| `insurance` | `policy_types`, `coverage_keys`, the `no_claims` scheme (CRM, SF-Klasse, classe di merito, bonus-malus) |
| `tolls` | brand names, for reference (the toll form reads `frontend/src/constants/tollSystems.ts`) |
| `data_sources` | recall providers (`rappelconso`…), an optional official register link and the fuel price provider |
| `registration_certificate` | markers that identify the document, plate regexes (as narrow as the national format: a plate that matches two countries detects neither), field P.3 energy codes, national categories (J.1) |
| `sources` | where every figure comes from: title, URL, date retrieved |

The shape is strict: an unknown key or an out-of-range value fails
`tests/unit/services/test_country_profile_service.py`, which loads every
shipped file.

### Inspection schedules

A schedule applies to the listed `vehicle_types` (and, optionally,
`fuel_types`). Its `steps` are read like this:

- the first step says when the first inspection is due:
  `first_after_years` after the first registration date;
- every later step says how often it recurs (`every_years`) and, optionally,
  until what vehicle age that rhythm applies (`until_age_years`, exclusive);
- the next due date is the previous one plus `every_years` of the first step
  whose `until_age_years` is null or above the vehicle's age at the previous
  due date;
- after a recorded test, `cycle_start` says where the next cycle starts:
  - `test_date` (the default): on the test date, with the cycle for the
    vehicle's age that day;
  - `carry_over` (NL, ES, LU): a test inside the lead window before the
    expiry it answers counts on from that expiry; a late test, or one before
    the window, counts from its own date;
  - `anniversary` (PT): on the next anniversary of the first registration
    whose window hasn't opened yet, early test or late. A 29 February car
    keeps the 29th in leap years;
- `age_on: cycle_start` (only with `carry_over`) reads the age that picks the
  cycle at the expiry the test carries over to, not on the test date;
- `first_test_carries_over` (only with `carry_over`) carries a first test done
  in the window before the first due date, or on it, over to that date (NL);
- `first_cycle_on_grid` (only with `carry_over`) keeps the first cycle on the
  grid (LU): a test before the first due date's window is due again on that
  date and doesn't count as a known expiry, and a late first test with nothing
  known runs to the second due date, or a full cycle at that date's cadence
  when that's later;
- `early_test_keeps_expiry` (only with `carry_over`) never lets a test before
  a known expiry's window end before that expiry (LU). It counts the cycle at
  the second due date's cadence until that date with `first_cycle_on_grid`;
- carrying over needs the expiry the test answered. The app knows it from X.1
  when that's before the earliest date the test could give and less than a
  cycle behind it, from the first due date with `first_test_carries_over`, or
  from a passed test logged before whose own expiry no unlogged test could
  move.
  Without that flag an X.1 on or before the first due date is no certificate
  to carry over to (LU, ES), though it still sets the baseline's due date. A
  failed test logged before says nothing about it;
- with none of those, a passed test counts from its own date, so it's never
  later than the law. In Spain a birthday inside the window where the cycle
  drops can make it earlier;
- a failed test never moves the expiry. With a retest window the re-test is
  due that long after the newest failure, or with `retest_from:
  first_failure` after the first one since the last pass, until a failure
  past that deadline starts a new run. Without a window it stays due on the
  expiry, or the first failed day when nothing says what that was;
- the reminder a failed test leaves carries the re-test flag (`retest`,
  migration 177). Marked done without a service record, the re-test passes
  that day, so ticking it off on the failed day schedules no second re-test;
- with nothing to schedule (the vehicle archived or sold, automatic reminders
  off, no profile, no schedule for its type and fuel, no first registration
  date) the engine switches its rule off, dismisses its reminder and stores
  why in `inspection_pause_reason` (migration 176). The next sync that finds
  the reason gone switches it back on. A rule off with no reason is the
  owner's stop, which a routine sync leaves alone.

Write `until_age_years` as the age on the day of the test. The Netherlands'
"fewer than seven years at the test" is `7`. A law that switches at the test
on the Nth anniversary, which may be done a little early, is `N-1`:
Luxembourg's second test is `5`, and Portugal's yearly tests from the eighth
anniversary are `7`. Don't do that on a guess. Spain's decree doesn't say
which day counts, so it stays `10` and reads the age at the expiry instead
(`age_on: cycle_start`): an ITV in the 30 days before the 10th birthday
carries over to it and goes yearly, as owners are told.

Examples:

| Country | Steps | Due at ages |
|---|---|---|
| France, cars | `4` then every `2` | 4, 6, 8, 10… |
| Luxembourg | `4`, every `2` until `5`, then every `1` | 4, 6, 7, 8… |
| Netherlands, petrol | `4`, every `2` until `7`, every `1` until `30`, then every `2` | 4, 6, 8, 9, 10… |
| Spain | `4`, every `2` until `10`, then every `1` | 4, 6, 8, 10, 11… |

A logged pass only sets a known expiry when no unlogged test could change
it: one that started from an X.1, the first Dutch APK date, Luxembourg's first
cycle or Portugal's anniversaries (a Luxembourg test before the first window
sets none), a Spanish first ITV by its due date, or, outside Luxembourg, a
pass before the window of every expiry it could have answered. From there the
reminder keeps the law's dates. Without one each pass counts from its own
date, so it can come early, by up to the lead window, but never late.

The `note` is shown next to the computed date: use it for regional rules and
exemptions the schedule cannot express (Belgium's regions, for instance).

### Fuel labels

Every nozzle sold in the EU carries an EN 16942 label: `E5`, `E10` or `E85`
in a circle for petrol, `B7`, `B10`, `B20`, `B30`, `B100` or `XTL` in a
square for diesel, `H2`, `CNG`, `LPG` or `LNG` in a diamond for gas. A
fill-up stores that label in `fuel_grade` (migration 144), next to the
octane rating and the US on/off-road diesel grade of #164.

The fuel form reads the `fuel` section of the resolved profile:

- `grades` lists the names drivers see on the pump (`SP95-E10`, `Super
  Plus`, `Gazole (B7)`, `HVO (XTL)`…), each mapped to a label, an octane
  rating when it has one, and the `fuel_type` it belongs to. The form offers
  the names that match the fuel dispensed; picking one fills in the label
  and the octane. « Other » opens the plain label list for that fuel type.
  A profile with no names for a fuel type still offers the plain list.
- `octane_scale` relabels the octane field « Octane (RON) » where Europe's
  research octane number applies; `AKI` (the US pump number) keeps the
  generic label.
- `diesel_dyed_distinction: false` hides the on/off-road diesel grade, a
  North-American question a European pump cannot answer.

Without a country, or with a country that has no profile, none of this
appears and the form behaves exactly as before.

### Tax types

A tax record's `tax_type` is a code from `backend/app/constants/tax.py`
(`registration`, `registration_tax`, `co2_malus`, `weight_malus`,
`circulation_tax`, `company_vehicle_tax`, `inspection`, `property_tax`,
`tolls`, `vignette`, `lez_sticker`, `parking_permit`, `other`). The UI shows
each code's translated label; a profile's `taxes.types` lists the codes the
country uses, in the order the form offers them, and `taxes.names` gives the
national proper name shown beside the label (« Malus écologique (Y.3) »,
« Kfz-Steuer »). Codes the profile does not list follow, so every type stays
reachable. A profile that names a code the constants do not know fails to
load (`test_tax.py` checks every shipped file). Adding a type is code-only
since migration 146: the constant, the schema Literal, the frontend list and
the two bundles; the database has no CHECK to update.

### Low-emission zones and compliance

`lez.scheme` names the country's sticker or registration scheme (`critair`,
`umweltplakette`, `lez_registration`, `ztl`, `dgt_label`), `lez.name` its
proper name and `lez.url` the official site. `GET /api/vehicles/{vin}/compliance`
reads the resolved profile and the vehicle's certificate fields
(`euro_emission_class`, `fiscal_power`, `co2_g_km`, `power_kw`, `eu_category`,
`national_category`, migration 147) and answers with the low-emission-zone
class, the next periodic inspection (from the automatic engine, with the
window it may be done in) and the Euro class. Only Crit'Air is computed
(`backend/app/utils/lez.py`, cars and light vans: electric and hydrogen 0; gas,
plug-in hybrids and petrol Euro 5/6 1; petrol Euro 4 and diesel Euro 5/6 2;
petrol Euro 2/3 and diesel Euro 4 3; diesel Euro 3 4; diesel Euro 2 5;
earlier vehicles unclassified); without a recorded Euro class it is estimated
from the first registration date, and the answer says so. The other schemes
only show the class a person sets by hand on the vehicle (`lez_class`), which
always wins. Everything is indicative: the UI links to the official site.

### Official recall registers

A profile can name an official register the owner can check:
`data_sources.recall_lookup`, with a proper `name` and an `https` URL. It is a
link, not a provider, and the Recalls tab shows it whenever the profile names
one, whether or not an automatic provider also covers the country. It opens in
a new tab and tells the owner to search there by VIN or plate; MyGarage sends
no vehicle data to the register and imports no results. Portugal points at
ACAP/IMT RECALL (`https://recall.motordata.pt/`), which has no public API. A
profile without the field shows no such link.

## Adding a country

1. Copy `EU.json` to `<CC>.json` (uppercase ISO 3166-1 alpha-2), set
   `"country"` and `"extends": "EU"`, and keep only the sections that differ.
2. Fill `names` with the proper names drivers use (« Contrôle technique »,
   « Kfz-Steuer »). They are shown as-is in every language; generic labels
   (« Technical inspection ») live in the i18n bundles, not here.
3. Cite every figure in `sources` with the official page you read and the
   date. Prefer the authority's own site (a ministry, the inspection body,
   the vehicle registry) over secondary guides.
4. Write `plate_patterns` per real national format, not one loose catch-all,
   and add the country's sample plates to `PLATE_SAMPLES` in
   `backend/tests/unit/services/test_registration_parser.py`. A shape another
   country also issues detects nothing from the plate alone; that's expected.
5. Run `cd backend && pytest tests/unit/services/test_country_profile_service.py tests/unit/services/test_registration_parser.py`.
6. Mention the country in `CHANGELOG.md`.

Figures change: an inspection cadence is reformed, a sticker scheme is
replaced. The UI treats every computed date and badge as indicative and links
to the official source, so correct the data file when the rule changes rather
than working around it in code.
