# Changelog

All notable changes to MyGarage will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Upgrade note

Browser sign-in moves to database-backed sessions. Everyone signs in once after updating; old JWT cookies are not accepted. The user-created widget API keys (`X-API-Key`) and the LiveLink/webhook credentials are unchanged. Scripts that call the API with the login `access_token` or `Authorization: Bearer` can no longer use them: the rest of the API now needs a signed-in session cookie, and widget API keys only cover the widget endpoints.

Migrations 172 and 173 are FATAL: startup stops if the session or two-factor schema cannot be applied. Migrations 176 and 177 are FATAL too: startup stops if the inspection reminder columns cannot be added. Migrations 178 and 179 are FATAL as well: startup stops if the tank ethanol column or the fill-up fuels table cannot be added. So are migrations 180 and 181: startup stops if the LiveLink Critical (high) alert line or the tank contents column cannot be added, or if the alert state column cannot be widened on PostgreSQL. The first-release `secret.key` file is no longer read; the settings encryption key (`settings.key`) still protects other secrets and now also protects TOTP secrets, so keep it with backups.

### Added
- The theme switcher has a System option that follows your device’s light or dark appearance automatically, including changes while the app is open. Existing theme preferences are unchanged.
- Portugal has a country profile: inspection reminders now follow the Portuguese cadence (4 years, every 2 years to age 8, then yearly, due on the registration day and month, with a re-test 30 days after a failed inspection), with Portuguese pump and tax names, the Bónus/Malus no-claims class, DUA recognition and Via Verde. A Portuguese car no longer falls back to the EU two-year cadence.
- The Recalls tab can link to an official national register when the country profile names one. Portugal opens the ACAP/IMT RECALL register in a new tab; it is a lookup link only, so no VIN or plate is sent and no result is imported.
- Local accounts can enroll an authenticator app for two-factor authentication, with one-time recovery codes that can be regenerated from Settings > System > Account security.
- Admins can require local two-factor authentication for administrators or for all local password accounts. The default is optional, and OIDC sign-ins continue under the identity provider's policy.
- A password or email change on an account with two-factor authentication asks for a current TOTP or recovery code. Account security, available to every signed-in person, can also sign out every other browser session and change their own password.
- Linking an SSO identity to an account with a confirmed factor asks for a TOTP or recovery code and signs out that account's other sessions.
- The sign-in code step has its own rate limit, `MYGARAGE_RATE_LIMIT_LOGIN_CODE` (default 10 a minute), kept above the five wrong codes that lock two-factor for 15 minutes.
- Fill-ups on a flex fuel vehicle can record the tank ethanol %, with a LiveLink suggestion in the fuel form and a one-tap LiveLink chip in the fill-up list.
- The Analytics page shows fuel economy by ethanol blend.
- A fill-up on a flex fuel vehicle can hold two or three fuels, each with its own volume, price and pump ethanol %.
- LiveLink tank sensors can be set to propane, fresh, grey or black water; holding tanks warn when they're getting full.

### Changed
- Existing Portuguese vehicles have their inspection reminders recomputed: cars past age 8 move to yearly, pickups and vans to a first inspection at 2 years, and motorcycles lose their schedule.
- In the Netherlands, Spain and Luxembourg an early inspection keeps the previous due date when the app knows it (an X.1 later than the first due date, the first Dutch APK or Spanish ITV, Luxembourg's first cycle, a logged pass well before its due date outside Luxembourg, or one that renewed a known date); otherwise the next one counts from the test day, never later than the law allows.
- Inspection windows count calendar months or the law's days instead of 30-day months.
- Renaming the automatic inspection reminder keeps it automatic under your name; one renamed before this release stays yours.
- The automatic inspection reminder says when its date was kept by the country's rules, or when a failed test left the earlier due date standing.
- Browser authentication uses sliding server-side sessions instead of two-hour JWTs. Sessions last 30 days idle and 90 days at most by default, while SSO sessions are capped at 7 days. They survive restarts and are revoked immediately on sign-out, password or email change, account disablement, role change, factor change, auth-mode change, admin reset, an SSO provider change, or a full backup restore.
- Sign-in responses no longer return an access token; the browser holds only an HttpOnly cookie. Extra `Authorization: Bearer` access-token authentication and the JWT cookie/secret settings were removed.
- CSRF tokens now belong to the session that issued them, and logout requires the token. Admin enforcement changes immediately revoke local sessions that have not completed two-factor authentication.
- Saving a sign-in mode other than SSO turns SSO off in the same save, and changing SSO's issuer or client ID signs out existing SSO sessions. A settings restore that changes the sign-in mode keeps the backup's SSO switch when the backup has one.
- Setting your own email or password from the admin user editor is disabled; Account security asks for the current factor when one is enrolled. Admins still change other users' email and passwords, and an email change signs that user out.
- Saving a profile preference is no longer throttled as a password check.
- Settings-key rotation now re-encrypts TOTP secrets too, so following the rotation steps does not make local two-factor authentication unreadable. The secrets warning in Settings names accounts whose two-factor secret can't be decrypted.
- Switching sign-in to local, or turning SSO off or blanking its issuer or client ID in local sign-in, is refused while no active admin has a password. In local sign-in with SSO off or not set up, the last active admin with a password can't be demoted, disabled or deleted. The admin who changes SSO's issuer or client ID stays signed in, so a typo can still be fixed.
- CSV export schema version 10 and JSON export schema version 11 carry the tank ethanol % and a fill-up's fuels. Older files still import.
- Topic discovery answers 503, not 409, when MQTT isn't set up.

### Fixed
- A photo over the size limit is refused by name when it's picked in the Add Vehicle wizard, a photo the server refuses shows the reason, and a failed photo no longer reads as a failed vehicle.
- The photo gallery's set-as-main and delete buttons show on touch screens, which can't hover to reveal them.
- The upload forms name every type the server takes, and the size limits they show and check for photos, attachments, documents and window stickers are the server's own (`MYGARAGE_MAX_UPLOAD_SIZE_MB`, `MYGARAGE_MAX_DOCUMENT_SIZE_MB`) instead of a fixed 10MB or 25MB.
- The document form no longer offers WEBP, which the server refuses.
- A supply receipt of the wrong type or over the limit is refused when it's picked, and a receipt that fails to upload no longer reads as a failed purchase, so trying again can't log it twice.
- A document read by a vision model on your network only goes to an address checked as local when it's sent, and names like `ollama` or `nas.local` are looked up instead of trusted.
- A wrong authentication code on a signed-in account-security action returns 400 instead of 401, so it no longer signs the browser out.
- A non-ASCII six-digit code is refused as an invalid code instead of producing a server error.
- Logging out of an already revoked session returns 401, so the browser clears its offline copy instead of stopping at a CSRF error.
- The break-glass two-factor reset tool deletes session-bound CSRF rows explicitly on SQLite.
- PostgreSQL full backups leave browser auth state out of the dump, so a manual `pg_restore` cannot bring sessions back. Restoring an older dump also needs the post-restore marker, described in the restore instructions and in Settings > Backup.
- The removed JWT environment variables (`MYGARAGE_SECRET_KEY`, `MYGARAGE_ACCESS_TOKEN_EXPIRE_MINUTES`, `MYGARAGE_JWT_COOKIE_SAMESITE`, `MYGARAGE_ALGORITHM`, `MYGARAGE_JWT_COOKIE_NAME`, `MYGARAGE_JWT_COOKIE_HTTPONLY`) log a startup warning when still set.
- On a two-factor account, a wrong current password counts toward the two-factor lockout when changing the email or password, regenerating recovery codes or turning two-factor off, and a miss that leaves the factor locked signs that browser out. A missing password isn't counted.
- Saving a user whose stored email has an uppercase domain no longer counts as an email change.
- A request that runs into a database deadlock or gives up waiting on a lock returns 503 to try again instead of a server error.
- On PostgreSQL, admin account changes and sign-in settings changes no longer deadlock with sign-ins, security changes, vehicle transfers or imports.
- An SSO sign-in that overlaps a change to SSO, the sign-in mode or its account's SSO link is now refused instead of keeping its session.
- A password sign-in that overlaps a 2FA policy change now meets the new policy, or has its session ended by it.
- A session ended mid-request now answers 401 instead of an error.
- On SQLite, a sign-in, account security change, vehicle transfer, share or import that overlaps an admin's change to its account now sees the change.
- Saving a reminder pack while your account is being deleted now answers 401 instead of claiming the name is taken.
- Making a one-off reminder repeat now counts it from its last service or today, instead of keeping the target it was made with (for one switched earlier, turn repeat off and on).
- The save-as-pack dialog now says why a reminder with no maintenance type is greyed out.
- Saving a done or dismissed reminder no longer renames the repeating reminder after it.
- Going over a rate limit, on sign-in or an export, now says to wait and try again instead of "An error occurred."
- Account email addresses that differ only in the case of the domain are treated as the same address: SSO sign-in finds the account whatever case the provider sends, and stored addresses get a lowercase domain.
- SSO sign-in no longer reads a padded, display-name or lookalike email claim as some other address: such a claim can't match or create an account by email.
- SSO sign-in turns away a username claim that isn't text (a multi-valued attribute, say) instead of failing with a server error.
- An inspection done a little early, just before a car moves to yearly tests, no longer skips a year (Netherlands, Luxembourg, Portugal). Marking the reminder done does the same straight away.
- A car first registered on 29 February gets its inspections in the right years.
- Netherlands: a petrol, electric or hybrid car goes to a yearly APK once it is seven on the test day, and every car goes back to two-yearly at thirty. Luxembourg shows its inspection window eight weeks ahead.
- A registration certificate whose country can only be told from the plate no longer comes out Dutch when the plate fits none of the Dutch series, and a plate two countries share sets no country.
- A failed inspection no longer starts a new cycle where the country has no retest window.
- Luxembourg's re-test is due within 4 weeks, and Spain's counts from the first failed ITV.
- In France, Germany and Italy a second failed re-test keeps the first re-test's deadline.
- Marking a re-test done on the day of the failed test no longer schedules another re-test, also after restoring a backup.
- Dutch CNG and hydrogen cars follow the diesel and LPG grid.
- In Luxembourg a late first inspection expires six years after registration, or a year after the test when that's later, and an early voluntary one never ends before the current expiry, as the law says.
- Retyping the automatic inspection reminder makes it yours and keeps its due date, also with repeat turned off.
- Turning off repeat on the automatic inspection reminder with a due date of your own makes it yours, so nothing moves that date back.
- A reminder pack, a new reminder, a service follow-up or a merge with the automatic inspection reminder's own interval leaves it automatic, and a last done date or service given with it counts as an inspection.
- Switching the automatic inspection reminder back on while the vehicle lacks a first registration date, a country with inspection rules or a schedule for its type now says what to add, also with automatic scheduling off or the vehicle archived.
- Switching the automatic inspection reminder back on with automatic scheduling off, or on an archived vehicle, makes it yours on the regular cycle, counted from a date or service you give with it, from a one-off reminder's own start or a newer inspection when you make it repeat, or else from the newest inspection on record.
- A reminder pack that skips the inspection reminder for missing vehicle data says what is missing.
- A reminder pack can't count one service for two of its items, and its preview says why.
- A reminder pack's preview shows where the automatic inspection reminder will count from, and no longer hides an unlabelled service behind ones other reminders use.
- A reminder pack's preview counts from a reminder marked done after the newest service, as applying the pack does, and says so.
- A reminder pack's preview no longer says a reminder keeps its own starting point when a newer service completes it or it's marked done today.
- A reminder pack's preview counts a reminder whose service was deleted or retyped to another type from where applying the pack does.
- Save as pack shows each reminder's interval in months, days or hours instead of a raw text key.
- Marking the stopped automatic inspection reminder done logs the inspection that day, and deleting a done one updates the next date straight away.
- The automatic inspection label shows only while the inspection rule is still automatic.
- A vehicle transfer applies the new owner's inspection settings straight away.
- A reminder retyped away from inspection no longer shows an inspection window or sends a window notification.
- An inspection reminder the app pauses from this release on comes back once the vehicle has a schedule again; one you dismissed stays dismissed until an edit of yours turns it back on (the reminder itself, the vehicle's country, dates or X.1, the auto-schedule preference) or you unarchive the vehicle.
- A vehicle archived automatically for inactivity now pauses its inspection reminder, like a manual archive.
- Without logins, turning the instance setting `inspection_auto_schedule` back on brings back, within a day, the inspection reminders it paused from this release on.
- Times of day in the LiveLink tabs and family cards follow the app's language instead of the browser's.
- Editing a fill-up's notes or other details, without changing its date or readings, no longer adds a second odometer reading when another fill-up shares its day.
- Exports list a day's fill-ups in the order they were logged, so restoring a backup keeps the fuel economy of same-day fill-ups.
- Saving a fill-up in gallons no longer stores a price kept without a unit at about a quarter of its value, and the fill-up list shows such prices per gallon.
- Money boxes show the currency's decimals when the app fills them in: an edited fill-up's total reads 11.60, not 11.6, and a gallon price 3.100.
- Settings > System shows one Family Management button at a time.
- A setting changed while signed in, like Number Format, now reaches your other open tabs without a reload.
- A theme change reaches your other open tabs too, signed in or not.
- The audit log line escapes control characters in usernames and resource ids, so a crafted value can't add a fake line to the server log.
- Adding a tank sensor no longer saves before its other readings are found.

## [3.12.1] - 2026-12-15

### Fixed
- A fill-up with no odometer counts toward the full tank it was bought in, placed by date, on every fuel economy figure (#337). The same goes for engine hours and L/hr.
- A partial fill-up can be saved without a reading; a full tank still needs one. Range-extender EVs get the Full Tank checkbox.
- A charging session on a plug-in hybrid or range-extender EV no longer splits the petrol tank's economy, nor does a propane bottle refill logged with an odometer.
- A partial marked as a missed fill-up voids its tank's figure instead of being ignored.
- On a plug-in hybrid or range-extender EV, a missed entry says whether it missed a fill-up or a charge, so it no longer voids or splits the wrong tank.
- On a plug-in hybrid or range-extender EV, a fill-up's fuel type follows what was filled, and ones saved with the car's fuel are relabelled.
- A new fill-up saves only the grades on screen, so the last fill-up's octane or fuel label no longer rides along hidden.
- Comparing two periods counts fill-ups with no cost in their fuel economy.
- The AI receipt reader drops the stray letter or symbol a station's logo turns into, so a Loves receipt reads "Loves", not "C Loves".
- Offline, a page not yet saved on the device says it needs a connection, keeping the nav, and opens by itself once the server answers again. A map or Quick settings' preferences say the same in place and offer a reload once the server answers. They used to show the error screen.

## [3.12.0] - 2026-12-11

### Upgrade note

Back up first. Migrations 166, 167, 169 and 170 are FATAL: if one fails, MyGarage refuses to start.

For a second or two on the first page load after updating, the old release's service worker is still in charge. If you sign in as another account in that moment and the network drops, it can show the previous account's saved copy of a page. Once the new worker takes over it deletes every saved copy of account data, so reload once after updating before switching accounts (#332).

### Added
- Log Reading on a tire takes notes, like editing a reading already did.
- The odometer list shows where each reading came from, and a synced reading's edit form says which record it follows.
- The engine hours list exports and imports its own CSV.
- Financing records export to CSV, and the tax and financing lists both have an Export CSV button.
- Export CSV on the Insurance page downloads every policy you can see, past ones included, one row per covered vehicle.
- Policy photos are read without the vision model: with it off, the server reads them with OCR in English and French, upright, and says when a photo can't be read.
- Search finds insurance policies by insurer, policy number or notes, expired ones included and accents matched in any case, and opens the Insurance page on that policy.
- Address Book gas stations show what you've spent there over how many fill-ups, and an average price per fuel in your units (a fill with two fuels on one cost counts in spend, not the averages).
- Tires export and import as CSV, one row per tire. Imported tires come in unmounted and sets are made by name; mount history and readings stay in the JSON export.
- A service line's Description list offers what you've typed before in that category, most used first, above the built-in suggestions (#320).
- Tire check: log the pressure (and, optionally, the tread) of every mounted tire in one save, from the Tires tab or Quick Entry.
- Fuel records keep attachments, and adding a fill-up or a service visit can attach its receipt or invoice, with AI reading on or off.
- Quick Entry logs brakes, notes and spot rentals, opens any of its forms from a `?action=` link and shows when you're offline.
- The home-screen shortcuts are Fuel, Tire Check, Odometer and Service. Engine Hours left them: Quick Entry offers it to vehicles with an hour meter.
- With sign-in off, Settings can open Quick Entry first on a phone. Each device keeps its own choice, off until turned on.
- Trailers, fifth wheels and travel trailers get tire tracking, plus brake tracking when they have brakes, on single, tandem or triple axles set from the trailer's Axles and Brake Type.
- The vehicle Analytics page shows service spending by category, Upgrades included.
- Quick settings has a Number format: a comma or a period as your decimal mark, or your language's own, for what you type and what the app shows (#332).

### Changed
- Strings missing from each language were machine-drafted and reviewed by a second pass, and are marked as drafts for native speakers to check (see TRANSLATING.md). Strings added since show in English until translated.
- Existing translations got a full review: placeholder text, wrong meanings, typos and mixed terms fixed in all eight languages.
- TRANSLATIONS.md shows each language's count of unreviewed drafts, including strings a machine kept in English.
- The translation check also blocks empty strings, changed leading or trailing spaces, and placeholders English doesn't have, like `{{user.name}}`.
- Maintainers can approve reviewed drafts in bulk with `bun run i18n:stamp --accept-drafts <lang>`, and bulk-accepting a translation PR only records the strings that PR changed.
- Translators can list strings whose English changed since they were translated: `bun run i18n:stamp --list stale <lang>`.
- `bun run i18n:stamp --draft-stale <lang>` marks a stale translation that still fits as a draft against today's English.
- Confirmations use the app's own dialog instead of the browser's pop-up.
- Family and user management open as side panels.
- Driving insights come from one database query instead of reading every speed reading.
- Unit conversions in forms and price columns go through one helper, and the units check refuses a `units-exempt` pragma that doesn't name a kind.
- The LiveLink wiki explains how MyGarage reads the units in a Torque upload.
- E2E installs no longer stall on font downloads.
- The notification bell polls only while the tab has focus, and keeps its list when a poll fails.
- Migration 097 no longer promises a later reminder check: a check it skipped stays off, and writes are still validated.
- On-track reminder bars warm toward yellow once they're past half full.
- Amber and teal progress bars are darker in light mode so they stay readable, Garage Analytics spend bars fill with the accent colour, and its category bars are shaded in light mode.
- Uploaded PDFs are read from their first 20 pages of text or their first 5 scanned pages, read within 60 seconds (30 for a policy scan with AI reading on, so the model keeps its share), and a photo too big to fit in about 52 megapixels is refused with its own message, with AI reading on or off (a JPEG is read smaller instead).
- PDF reads take turns, and an upload that waits more than 45 seconds is told to try again in a moment; a window sticker upload then says the sticker on file was kept and offers the retry.
- A scanned policy that runs out of OCR time, or finds the PDF reader busy while rendering it, goes to the vision model with AI reading on; with it off, the pages read come back with a warning that the rest weren't. A reader busy before the scan is read, or with AI reading off, still says to try again.
- A search hit or calendar link to a current policy opens the Insurance page with history off; only an expired policy turns it on.
- CSV imports read column names in any case or spacing, and refuse a file with two columns for one name.
- A fuel receipt upload takes a PDF or a JPEG, PNG, WebP, HEIC, GIF, BMP or TIFF image whatever its file name, says so when it gets anything else, and says when a photo is too large to read.
- A receipt, policy or registration read that takes more than 90 seconds stops and says it took too long, before Cloudflare's default 100-second proxy timeout would show its own error page.
- Translators: the English search hint and no-results text (`nav:searchHint`, `nav:searchNoResultsBody`) now mention insurers and policy numbers, so the other eight languages' copies are stale.
- A new service visit's first line starts as Maintenance, and a line you add copies the category of the one above it.
- Offline, only vehicle detail, analytics and photos show saved data; the dashboard and lists need a connection (#332).

### Fixed
- On a phone, opening a form no longer opens the date picker or the keyboard by itself; on iOS the picker opened off the side of the screen (#332).
- The "Read as" hint under a number box shows the number it read without separators, and says where to change the decimal mark (#332).
- Edit forms show stored numbers with your decimal mark, so changing a digit of a `1,779` price no longer saves 1779 in comma languages (#332).
- In comma languages, typing `1.000` (a thousand) over a stored `1.0` in vehicle specs or a window sticker review now saves it instead of keeping the old value (#332).
- Typing text that isn't a number into an insurance premium, a DEF fill level, a spot rental bill's amounts or a new vehicle's year no longer breaks the form (#332).
- Volumes, hours, file sizes, chart axes and other numbers that ignored your language's decimal mark now use it (#332).
- Signing in while the app is still loading no longer gets undone by an older session check (#332).
- One account's data can no longer show for another after a switch: the service worker keeps no copies of account data (#332).
- Adding a user, creating the first admin and a new SSO user's first sign-in work again on databases created before March 2026, which failed on a missing `created_at`.
- A VIN with an I, O or Q in it now says why it was turned down, instead of "Failed to validate VIN".
- The AI receipt reader reads a receipt app's screenshot whole (its gallons, price and total were dropped), and a date the form can't take comes back blank instead of turning the date field red.
- The notification bell updates as soon as a brake change raises or closes a reminder, not up to a minute later.
- A crafted PDF can no longer freeze the whole app while it's read: PDFs are read in a separate process that's stopped when its time runs out.
- The top navigation folds into the menu button when its links don't fit, instead of scrolling the page sideways.
- The red Admin badge is hidden from 900px up, so English top links fit for admins on a 1280px screen.
- The empty reminder list reads "No completed reminders" instead of "No done reminders", and translates in every language.
- A Polish record count showed in Ukrainian.
- Supplies counted in units take whole numbers: 2.5 oil filters is refused in the API, the history modal and the visit form. Fractions already saved stay as they are.
- Engine hours on service visits use the language's number format (1.234,5 hr in German).
- LiveLink's Active DTC list sorts by last seen, like Cleared and All.
- Chart tooltips, axes and colours follow the light theme.
- Calendar colours follow the theme.
- Drawer forms line up with their header.
- Dashboard stat captions no longer split words.
- The dashboard no longer scrolls sideways on phones narrower than 372px.
- A vehicle's Analytics page loads once, with one spinner, in the vehicle's own distance unit.
- LiveLink percentage readings get a fuel, engine or electrical category instead of Other; migration 165 files the existing ones.
- Daily telemetry summaries cover household days instead of UTC days; migration 164 stores their date as a plain date.
- The offline copy of Analytics is kept per account and cleared at logout.
- Offline, the Analytics banner names the range the cached copy covers.
- Restore refusals at startup read more plainly.
- Report CSVs and the tax deduction PDF include service visits with no line items; their cost is blank when nothing was recorded.
- PDF reports accept a lowercase currency code (gbp prints as GBP).
- Report filters answer a malformed date or year 0 with a 422 naming the field, and an empty date or year means no filter.
- A tire reading shows the corner the tire had on its date, in the API and the reading editor, where the mount history is dated.
- The window sticker drawer reloads the vehicle page once, and after an upload it couldn't confirm it reloads on close instead of offering a retry that could race it.
- A write no longer hangs when fetching the CSRF token stalls.
- A tab still showing you signed in notices when sign-in was turned off elsewhere.
- Signing out while a page was loading your account no longer marks this browser's offline data as yours.
- A synced odometer or hour meter reading's note can be edited without cutting it loose from its record, a note can't fake that link, a same-day fill-up or visit adds its own reading instead of taking over one with a note, and editing the record never deletes a reading with a note.
- Deleting a DEF record removes the odometer reading it synced, never a fill-up's, and editing a fill-up's DEF record no longer adds a second reading.
- The notification bell says when it couldn't load your notifications, with a retry, instead of showing an empty inbox.
- Deleting or re-dating a service visit, or clearing its reading, gives a same-day fill-up its reading back.
- Editing a fill-up no longer leaves its DEF record's reading behind on the old date.
- Export, report and analytics downloads, the Garage Analytics CSV included, are dated by the household's day instead of the server's or the browser's (the annual cost and tax deduction PDFs carry their report year), and the toll CSV keeps its dated name.
- Importing the household insurance CSV on one vehicle is refused, since it would put every policy on that vehicle.
- A tire CSV import refuses a file without a column only a tire file has (Size, DOT, Tread Depth, Min Tread, Pressure, Retired On or Position), so a DEF export can't come in as tires, imports a tire with a blank sidewall, skips blank rows, and doesn't count a retired tire as a stored one's duplicate.
- A CSV import's out-of-range number is named by the file's column and unit, and NaN or Infinity is a row error instead of failing the upload.
- A sideways window sticker photo is turned upright before it's read.
- The API schema now describes the 422 body the server sends: `{error, message, details}` for a validation error, `{detail}` for anything else.
- A server limit on a number shows under its field in your units (miles, gallons, °F), at the precision the field takes.
- A rule the server checks, across the form, on a line item or coverage or on one field, shows its own words in the form's banner or toast instead of "check your input", and those words never name a field the way code does.
- The warranty, engine hours, note and odometer forms show the server's message under the field it's about.
- A new fill-up says it needs a reading and an amount before it's sent.
- A reminder's interval can be negative for a mark already passed, as long as the target stays above zero; one at zero or below is refused before saving.
- Agreeing to send a policy scan to an outside vision model sends only the file you agreed for, and a policy read that answers after you picked another file is dropped.
- A policy link opens history only for a policy that has expired, checked against fresh lists, and a later link to a current policy doesn't keep it on.
- A photo Pillow refuses as too large says so, and a little-endian BigTIFF fuel receipt is read.
- An OBC trip duration over 10,000 hours is refused under its field; one past about 596,000 hours used to fail to save on PostgreSQL.
- A save error on a field in a fuel record's closed More details panel opens the panel and shows the message; the save used to do nothing on screen.
- A bad amount under folded « more coverages » on a policy opens the list and keeps it open while you fix it; the save used to do nothing on screen.
- A fuel record on a range-extender EV has a litres box and one on a petrol plug-in with electric as its second fuel has a kWh box, a receipt read fills only the boxes the vehicle shows, and a charge receipt (kWh, no litres) is priced per kWh as printed, a fill per volume; a receipt price the vehicle has no box for is left out, and a receipt or pump price is cleared when the basis is changed.
- A charge typed into the fuel form, on an EV, plug-in or range-extender, saves its price per kWh and a fuel fill per volume, the price basis offers only the amounts the vehicle has, and the total is worked out on the amount the price is for (none for a price per tank or per weight; an edit re-totals only when that amount, the price or the rebate changes, and saves once the vehicle has loaded; a new one priced on an empty or 0 amount asks for it before saving); a charge used to save as a per-volume price, divided by the gallon on gallon accounts.
- EV charges saved per volume move to per kWh in migration 168 when they have no price, or when their own cost or two of the vehicle's other charges prove the price, restoring one the form divided by the gallon; the rest are left as they are.
- A range-extender's fuel record shows the linked station's pump prices, as a petrol car's does.
- Fuel, DEF and odometer forms take a reading up to the server's 99,999,999 km (the same distance in miles), and one past it says the limit in your unit.
- The annual cost summary PDF counts a visit once in each row it paid into: Collision and Upgrades visits were also in the Service & Maintenance row, so the grand total counted them twice.
- Completing a reminder into an existing visit, or adding or deleting a single line item through the API, now updates the visit's category, but only when every line on it has one.
- A service visit with lines in different categories now splits its cost by each line's category (a line with no category counts under its visit's) in analytics, the garage page and the annual cost summary, instead of counting it all under one.
- Editing a service visit keeps an imported visit's category (one none of its lines has) while a line with no category is left on it, and otherwise picks it from the lines as before.
- Changing the spending anomalies window no longer reloads the whole Analytics page.
- Screen readers now announce loading and status messages that used to appear silently.

## [3.11.3] - 2026-11-23

### Upgrade note

Back up first. Migration 162 is FATAL: if it fails, MyGarage refuses to start.

- 162 adds `supply_usages.cost_estimated`.
- 163 prices still-unpriced visit supply usages as of their visit date.

### Changed
- The line item cost reads "Cost (parts + labor)" and the supply side reads "Supplies", with a note that supplies come from your own stock.

### Fixed
- iPhone PWA: the header, Quick Entry, drawers, toasts and modals now clear the notch and home bar (#305, #308).
- Quick Entry lists every vehicle an admin can write to, including vehicles with no owner (#308).
- Supply usages are priced as of the visit date. A visit with no earlier purchase gets the all-time average, marked Estimated, which settles once an earlier purchase is added (#307).
- The date field gets its own row on phones in the Fuel, DEF, Propane and other forms, so the iOS calendar stays on screen.
- A purchase delete refreshes the visits it re-priced.
- Import/export: an estimated usage matches at any price on re-import, same-day visits export in id order, and a restore moves the exact matching usage first.

## [3.11.2] - 2026-11-18

### Fixed
- Supplies logged on a service visit before their purchase cost was entered now count in the visit total, and the editor shows what the save will store (#301, thanks @RazzStudio)
- Upgrading runs migration 161, which prices the supply usages already logged this way and corrects their stored visit totals, so some past visit totals will go up

## [3.11.1] - 2026-11-15

### Security
- Bump dnspython to 2.9.2 in the backend lock (CVE-2026-128089 / GHSA-vvf4-9x63-8xvv, CPU and memory blowup parsing WKS records in zone files). MyGarage only gets dnspython through email-validator, never parses zone files and never imports it at runtime, so this clears the alert rather than closing a reachable hole

### Fixed
- Save and Cancel no longer slide off-screen in the tire reading drawer on phones; the page headers that were wider than the screen now wrap (#298, thanks @professionaltart)
- iPhone no longer zooms in when you tap a form field, and date fields fit their box
- Analytics totals no longer overlap the next tile on phones, tablets, or at six tiles across

## [3.11.0] - 2026-11-12

### Added
- Russian translation of the whole interface (#294, thanks @grachevko)
- Russian ruble (RUB) in the currency picker (#294, thanks @grachevko)
- Europe/Moscow in the household timezone picker (#294, thanks @grachevko)
- European VIN decoding with AutoRef (your own key; the free Test plan has 50 requests a month), set up in Settings > Integrations. Automatic asks AutoRef first for European countries and falls back to NHTSA, and the VIN step can pick the decoder (#219, thanks @marcomatrella)
- When a VIN matches several versions, AutoRef lists them to pick from instead of filling the most common one
- Make and model pickers with brand logos in Add Vehicle and the reference vehicle form (#219, thanks @marcomatrella)

### Changed
- **BREAKING (API):** the legacy `/api/shop-discovery` routes are gone; use `/api/poi`
- New garage app icon for the browser tab, the home screen and the installed app (#293, thanks @dpruddel)
- Engine hours round to one decimal everywhere, like tires and brakes
- A vehicle's current hours are capped at 999,999,999.9; a bigger value used to be stored and then broke its reminders
- CSRF tokens and pending SSO links are stored hashed; you may need to sign in again after the upgrade if you're mid-link
- `DELETE /api/settings/{key}` answers 422 for a key the settings API can't write, like a save does
- Makes and models are saved in Title Case, so HONDA reads Honda and MERCEDES-BENZ reads Mercedes-Benz. Migration 159 rewrites the ones already stored
- New installs start with a blank ntfy topic instead of the shared `mygarage`, since anyone who knows a topic can read it on ntfy.sh
- The sign-in key file follows `MYGARAGE_DATA_DIR`; a key already at /data/secret.key is copied over, so nobody is signed out
- Window sticker and document uploads follow `MYGARAGE_MAX_DOCUMENT_SIZE_MB` (25 MB by default) instead of a fixed 10 MB and 25 MB
- Backend type checking: three pyright rules that were off are now errors, and the tests are checked in a standard-plus mode
- Translation progress counts strings that stay the same in every language (brand names, abbreviations like VIN, placeholder-only values) as translated, so a finished language reads 100% (#294, thanks @grachevko)

### Fixed
- Equipment (Standard/Optional) shows on every vehicle but plain trailers, on phones too, not only after a window sticker.
- The Test buttons in Settings > Integrations show their result under the button, not at the top of the page where it was easy to miss.
- Add Vehicle: a second VIN decode adds what it found to the nickname, and the European VIN notice only asks for the year when the VIN doesn't carry it.
- Check NHTSA reports an NHTSA outage instead of "no new recalls".
- The milestone and CarComplaints switches read the same on every screen when nothing is stored.
- A setting the server refuses is named in the save message.
- PDF tables fit the page, a cut description ends in "…", and the hours PDF fills its Source column.
- The backup refusal and the Settings banner name the encryption key setting that is actually broken.
- Error messages say "not found", "no permission" or "session expired" instead of "check your input", and show the server's reason on a 503.
- Creating a widget API key shows the real error.
- A failed photo edit, service visit delete or vehicle export or import shows one error line instead of a title over the same message.
- An empty settings key file (left by a crash on first start) gets a new key instead of leaving secrets switched off for good.
- An on/off setting only takes on/off values; migration 160 tidies stored ones.
- A setting with an invalid character answers 422 instead of 500.
- Long LiveLink parameter names answer 422 instead of failing on PostgreSQL.
- An hours interval or reminder due hours that rounds to zero answers 422, instead of a 500 for rules and recurrences or a reminder silently stored at 0.0.
- The Settings secrets banner updates after you re-enter a secret, without a reload, and names secrets by label instead of setting key.
- Settings > Files and System drop a load error once a reload works.
- Restoring a backup answers a bad file name with 400 and a missing one with 404 first, not 503 while a secret is still waiting to be encrypted.
- A Settings change made while the previous save is still finishing gets saved too, instead of dropped.
- Editing a service visit no longer fails with "Database constraint violation" when one of its items holds a category the app doesn't know (from a restored backup).
- The LiveLink MQTT settings load when the stored broker host or username is empty, instead of failing.
- Importing a vehicle backup skips an insurance coverage whose key isn't text, with a warning, instead of failing the whole policy.
- The POI provider usage counter reads a blank stored count as zero instead of failing.
- The compliance inspection status reads an anchor kind the app doesn't know as empty, like the rest of the app.

## [3.10.0] - 2026-11-05

### Upgrade note

Back up before you upgrade. Coming from 3.9.0, migrations 133 to 135, 143 to 145 and 147 to 158 are FATAL: if one fails, MyGarage refuses to start. From 3.10.0-rc1, 153 to 158 are new; from 3.10.0-rc2, 156 to 158 (date format, visit reference numbers, recall and warranty line items). All of them are FATAL, and the backup steps below cover them.

Back up `settings.key` after you upgrade, and keep it apart from your backups. Secret settings (the SSO client secret, the notification tokens, webhook URLs and SMTP password, the LLM and POI provider keys, the LiveLink MQTT password, and the webhook ingest token) are now encrypted at rest. The key is generated on the first start at `/data/settings.key`, unless `MYGARAGE_SETTINGS_KEY` holds it or `MYGARAGE_SETTINGS_KEY_FILE` names the absolute path of a file that does. Neither settings backups nor full backups include it, on purpose: on a new host without it, a full restore brings every secret back unreadable and a settings restore skips them, so you re-enter them. Once either variable is set, MyGarage uses it instead of the file, even when its key is wrong, so put the key already in use into it.

Don't downgrade without a plan for the secrets. An older version reads the encrypted values as literal text, and so does its restore of a backup made by this version. Before you downgrade, plan to restore a settings or full backup taken before the upgrade, or to re-enter every secret.

Keep every key you retire. To rotate, put a new key first in the keyring (the file or the variable, with keys separated by commas or newlines) and the old one after it, restart, and check that the log line `Encrypted N, re-keyed M, unreadable: ...` says `unreadable: none`. Then remove the old key and restart again. Removing a key makes every backup taken under it unreadable for secrets, even though the live settings moved to the new key, so keep old keys somewhere safe outside the keyring if you may restore an old backup. A key is a base64url-encoded 32-byte value, such as the output of Python's `secrets.token_urlsafe(32)`.

The encryption needs no migration and nothing else from you. The first start encrypts the stored secrets and logs how many. If MyGarage can't write `/data/settings.key` and neither variable is set, the secrets stay unencrypted and keep working, but saving one answers 503, and so does creating or restoring a backup while any of them is unencrypted, until you set `MYGARAGE_SETTINGS_KEY` or make the data directory writable. Settings shows a banner while the key is unavailable or a secret can't be decrypted.

The old plaintext can outlive the encryption inside the database files. On SQLite the first start zeroes the old copies of the rows it rewrites (`secure_delete`) and truncates the WAL, but plaintext freed by edits made before the upgrade can stay in free space, which a full backup copies, until a `VACUUM`. On PostgreSQL the pre-upgrade values stay in the table's files (VACUUM frees that space but doesn't zero it) and in the WAL until both are reused; `pg_dump`, and so a full backup, doesn't carry them.

The encryption protects the secret settings in every copy that leaves without the key (backups, `pg_dump`s, a database file attached to a bug report), apart from the remnants above. It doesn't protect against someone who has the whole data directory with `settings.key` in it.

The scheduled recall check now follows the Recall Check Interval in Settings > Integrations instead of running every Sunday. Upload size limits are set with `MYGARAGE_MAX_UPLOAD_SIZE_MB` (photos and attachments) and `MYGARAGE_MAX_DOCUMENT_SIZE_MB` (documents), not in Settings; the Files tab shows the limits in force.

Back up before you upgrade. Migration 133 is FATAL: if it fails, MyGarage refuses to start. Make a full backup from Settings > Backup > Create Full Backup, or as an admin call `POST /api/backup/create-full`. Migration 133 records how each odometer key was read before (km for a standard PID key like `A6-ODOMETER`, miles for a named one like `ODOMETER` or `MILEAGE`) on each WiCAN with no odometer unit set that already sent it, so its odometer reads as it did before, whatever its config declares now.

Migrations 134 and 135 are FATAL too, so the same backup covers them. A full backup on PostgreSQL runs `pg_dump`; to back up by hand, use `sqlite3 /data/mygarage.db ".backup /path/to/copy.db"` on SQLite (never a plain copy of the live file) or `pg_dump` on PostgreSQL.

Migrations 143 to 152 are FATAL as well, all but 146, so the same backup covers them.

On PostgreSQL, MyGarage now pins every database session to UTC. Before, a server whose timezone wasn't UTC (a `TZ` on its container is enough) stored the times the database stamps itself, like most created and updated times, in its own zone, hours off. Migration 134 converts those stored times to UTC once, apart from seven columns the app also writes itself (such as users' and vehicles' updated times): it can't tell those rows apart, so it leaves them alone. A UTC server has nothing to convert. If the session zone came from MyGarage's side instead (`PGTZ`, `PGOPTIONS` or a connection option), nothing is converted, the log warns and names the zone, and the migration doesn't run again: times stamped before the upgrade stay in that zone and new ones are UTC. To have them converted, restore the backup you took, take the zone setting out of MyGarage's environment so 134 reads the server's own zone (the one the app wrote in, since its driver ignores `PGTZ` and `PGOPTIONS`), and start this version again.

On PostgreSQL, any migration that fails before 134 has run now stops startup, FATAL or not, and so does a failure to switch the migration run to UTC once 134 has run. Starting with the conversion still pending would write UTC times that it then shifts. Fix the logged error and restart.

If you ran an unreleased build of main from commit b241336e on, against PostgreSQL in a non-UTC zone, that build already stored the created times of LiveLink devices, their declared units and odometer readings in UTC, and 134 shifts those by the server's offset. Released versions aren't affected.

Migration 135 widens 14 columns on PostgreSQL, so prices keep four decimal places and temperatures, consumption, tank sizes, trailer sizes and supply quantities keep what you type. On PostgreSQL a fuel or DEF price saved before this version was already rounded to three places and keeps that rounding: a UK 6.000/gal saved before still reads 6.001 until you re-enter it.

On SQLite, migration 136 rounds the numbers already stored to their column's places once, so older rows compare like new ones. It isn't FATAL: if it fails, MyGarage starts anyway and it tries again on the next start.

If you still have the 3.3.0 odometer repair to run, make this version's first start a maintenance-mode one (`MYGARAGE_MAINTENANCE_MODE=1`: it runs the migrations and takes no readings), run the repair then in the 3.3.0 order (backfill, normalize, fix sessions, recompute), and restart without the variable.

Rerunning `tools/recompute_session_aggregates.py` changes the figures on a drive that starts exactly where the device's previous drive ended, since the reading they share now counts toward the earlier one only.

A speed a device declares in mph (in a WiCAN HTTPS config or a topic map's unit) is stored as km/h from now on. Earlier history from those devices stays in raw mph. A parameter labelled mph is relabelled km/h, and its alert lines are rescaled to km/h, when its first mph reading on this version arrives.

Migration 137 closes any duplicate active DTC rows a vehicle has for one code, keeping the newest, before it adds the index that allows one active row per code. The closed rows stay in the history with a note saying why. It isn't FATAL.

Torque sends `TORQUE_ODOMETER` in km, so a Torque device set to odometer unit `mi` with `TORQUE_ODOMETER` as its odometer has stored that odometer 1.609x high since the switch. Migration 139 logs a WARNING naming each such device. Back up first, then run `python tools/repair_wican_odometer_unit.py --device-id <id> --key TORQUE_ODOMETER --to km` inside the container, with MyGarage stopped or in maintenance mode. It's a dry run until you add `--apply`, and it rescales the readings, odometer records, trips and daily summaries from the switch on and clears the unit. `tools/backfill_livelink_odometer.py` refuses such a device until it's repaired.

Migration 155 moves a motorcycle, bicycle or e-bike that follows its type's wheel layout onto front and rear: an axle whose tires or brakes used one position (such as FL) moves to F or R, and an axle that used two is left for you to sort out. A boat, snowmobile, generator, small engine or attachment that has tire or brake records is set to four wheels, so its tabs stay.

### Added
- Advanced statistics on a vehicle's Analytics page: running and ownership cost, fuel-ups and expenses, with insurance counted over its days in force or as paid
- South African Rand (ZAR) currency
- LiveLink offline alerts cover sensors with no status topic, such as a Mopeka gateway: a live reading marks the sensor online, and it alerts once when it goes quiet
- LiveLink device responses carry `online`, and the device list's status reads it
- `tools/repair_wican_odometer_unit.py` repairs a WiCAN odometer read in the wrong unit, either way (`--to km` or `--to mi`), or a Torque odometer read as miles (`--key TORQUE_ODOMETER --to km`), and the 409 on a unit change names it. Repaired readings, latest values and trip odometers keep their fraction, and the daily summaries are rescaled too
- The vehicle JSON backup (schema 9) also carries financing, tax, toll tags and toll transactions, warranties, and spot rentals with their bills, and writes the whole vehicle record, exterior and interior colours included. A restore reads the new sections back; it never overwrites the vehicle record
- Imports report warnings beside errors, for rows that came in but not whole: a fuel station or driver this instance doesn't have (kept as text), a toll whose tag didn't import, or an old reminder that kept its date but not its mileage
- The JSON import's message lists its errors and warnings, not only counts, and the fuel and odometer CSV imports list their warnings beside their errors. Each list shows the first five and how many more
- A JSON import that refused rows shows a warning instead of a success, and the fuel and odometer CSV messages stay up longer while they list errors or warnings
- The vehicle JSON backup (schema 9) also carries tires with their sets, mount periods and readings, brakes (axle setup, jobs and measurements), the maintenance rules with their reminders, your own reminders in every status, recalls, DTCs, and the supplies kept for the vehicle with their purchases and usages
- A service visit in the JSON backup carries the supplies it used, so a restored visit's total includes them again. A supply shared across vehicles, or kept for another vehicle, is found by its name, part number and unit, or added with no stock and a warning
- Restoring a vehicle whose supply was used on another vehicle's visit counts that use once, in either restore order, and that visit's total includes it
- Restoring only the supply's vehicle warns about the use it can't count
- The fuel CSV (schema 8) carries kWh, Propane Volume, Tank Size, Tank Quantity and Price Basis, so an EV charge or a propane fill-up round-trips
- Number fields say how they read a value like 1,234: "Read as 1,234" shows under the field
- Vehicles without a VIN (#226): tractors, mowers, generators, small engines, attachments and other equipment go in with a serial number, HIN, chassis number, asset tag or nothing; the VIN step has a No VIN tab
- Tractor, Mower, Generator, Small Engine, Attachment and Equipment vehicle types, hour-tracked by default, with Small Engine & Tractor Service and Attachment Lubrication reminder packs (#226)
- A vehicle entered with a made-up VIN can switch to its real serial number in Basic Information (#226)
- Country setting (#211): per person, per vehicle (registration country and first registration date) and an instance default, with profiles for France, Luxembourg, Germany, Belgium, Italy, the Netherlands, Spain and an EU baseline
- Periodic technical inspection reminders from the country profile (#211)
- EU registration certificate import in Add Vehicle and on existing vehicles (#211); the holder's name is never read
- A French registration certificate's next inspection date (X.1) sets when the inspection reminder is due (#211)
- Optional document reading with a vision model for scanned certificates and insurance papers (#211); text PDFs stay offline, and MyGarage asks before sending a document to a model outside your network
- European VINs: a bundled WMI table fills in what NHTSA leaves out (#211)
- EN 16942 fuel labels on fill-ups, and octane recorded as RON or AKI (#211)
- Euro class, fiscal power, CO₂, power and Crit'Air on the vehicle (#211)
- Extensible tax types with EU codes (#211)
- European insurance policy types, coverages and a no-claims class, plus a French policy reader (#211)
- RappelConso recalls for vehicles registered in France (#211)
- French fuel prices near a saved station (#211)
- French, Spanish and Portuguese toll systems (#211)
- Reminder pack names and descriptions are translated (French: « Vidange et filtre à huile », « Permutation des pneus »…); packs you saved keep the name you typed.
- The next inspection deadline (X.1) shows in Basic Information, where you can correct or clear it.
- Tires and brakes follow a per-vehicle wheel layout: motorcycles get front and rear, plus trikes, duallies and no wheels (#272)
- Date format setting in Quick Settings: English dates month-first (10/24/2026) or day-first (24/10/2026), PDF reports included (#278, thanks @dpruddel)
- Invoice, PO and work order numbers on a service visit
- Recall and warranty line items (linking a recall resolves it on the visit's date)
- The login signs in on its own after you pick a saved login in Safari or the Passwords app (#280, thanks @dpruddel)

### Changed
- An engine-off stop shorter than the drive gap no longer splits a drive
- The NHTSA recalls switch in Settings > Integrations is honoured. Off, NHTSA isn't asked: the Recalls tab says where to switch it on, the scheduled check skips NHTSA, and the old check-nhtsa endpoint answers 409
- The Recall Check Interval is honoured. The scheduled check runs daily at 2 AM UTC and checks your vehicles once the interval has passed since the last check. If NHTSA fails to answer for any vehicle (no connection, an error status, or a response that can't be read), the last check time stays put and the next day's run tries again
- The window sticker upload switch in Settings > File Management is honoured. Off, uploading or replacing a sticker and the OCR test answer 409, and the vehicle's edit drawer hides upload and replace. The sticker already saved can still be viewed and downloaded
- The window sticker OCR switch is honoured. Off, an upload saves the file without a scan and says so, and leaves the sticker's details (MSRP, options and so on) as they are. Every such upload clears the previous scan's parser, confidence score and extracted VIN, since they would describe a file that wasn't scanned. The OCR test answers 409
- Every on/off setting is read the same way by the backend and the UI: true, 1, yes and on, in any case, are on, so they no longer disagree about a switch stored as "1" or "yes". A switch saved through the settings API or a settings restore as true/false, 1/0, yes/no or on/off is stored as "true" or "false"
- Settings > File Management shows the upload limits in force, read-only: the size cap and file types for photos, attachments and documents, the two environment variables that set the sizes, and the storage directories. Admins can read the same from `GET /api/settings/upload-limits`
- The NHTSA, CarComplaints and window sticker switches are readable from `/api/settings/public`, so non-admins see the CarComplaints link on the Recalls tab, and the UI follows the switches for them too
- WiCAN odometers follow upstream: `ODOMETER` is km and `ODOMETER_MI` is mi, and a unit the device declares in its HTTPS config wins. Existing devices keep their reading of every odometer key (migration 133)
- `ODOMETER_MI` is read as miles and stored as km from every source, not just a WiCAN, so a topic mapped to it shows what was sent. Readings stored raw before are moved to km (migration 133); a vehicle where another device may also have sent it keeps its latest value and daily summaries as they were
- An odometer's parameter is labelled km, the unit it's stored in, and one labelled miles by an earlier version is relabelled
- Odometer keys a WiCAN records, like `ODOMETER_KM`, count for the unit-change guard, session odometers and the repair tools too, and LiveLink shows an odometer as a distance when its parameter says km, which MyGarage now labels for the odometers it converts, unless another device sends the same key unconverted
- An SD card odometer is stored like a live one: in whole km, and dropped past 1.6 million km or more than 16,000 km above the vehicle's records
- LiveLink threshold alerts show the value and the line in your units. Alert lines are stored in metric, and a reading with no known quantity prints as stored
- A sensor's offline alert says to check the device instead of the vehicle battery, and offline alerts name the vehicle by its nickname first
- SD settings refuse an address, and the manual SD pull answers 422, for devices without an SD card, and device commands are refused for devices that don't take them
- Saving the Mosquitto settings applies them at once: switching MQTT off stops the subscriber, switching it on starts it, and a broker change restarts it
- Topic discovery answers 409 when MQTT is off or has no broker, and 502 with the broker's reason when it refuses, instead of an empty list or an error
- Retained MQTT messages are ignored, so a reconnect no longer restamps a dead device's last values as new. A retained LWT `offline` still counts
- The units a WiCAN declares at boot are kept per device, so they survive a MyGarage restart
- Deleting a preset sensor is admin-only
- Device and broker statuses, preset descriptions and reading labels are translated, and refused device and SD actions show the server's reason
- A reminder's Service due notification is a heads-up sent once, when the reminder turns due soon: 30 days before it's expected, or 90% of the way to its target when there's no driving rate to project a date from. Changing its due date, distance or hours arms a new one
- The first reminder check after upgrading sends a heads-up for each reminder already due soon that hasn't been notified before, as long as Service due is switched on and a notification service is set up. A smart reminder an earlier release already notified in its last week gets none. After that, each reminder gets one when it turns due soon
- An overdue reminder is sent as Service overdue, at high priority, at most once a day until it's done, dismissed or snoozed
- Settings > Notifications no longer has the Service due lead-time fields (days and distance before), which nothing read; the heads-up follows the reminder's own due status. The settings API refuses (422) `notify_service_days` and `notify_service_miles`
- The notification bell lists reminders due soon by that same rule, so up to 30 days out instead of 14
- A reminder with two or three targets shows what's left on each in the reminder list, the progress bar's own first
- Low-tread reminders show the tread and the minimum in the notification bell, on the calendar and in the PDF report's Due column
- A reminder's calendar description, in the app and in the iCal export, is "Reminder" instead of naming its type ("Reminder (smart)")
- The reminder list refreshes every minute while it's open, so a fill-up logged from Telegram or LiveLink moves it without a reload
- The service CSV (schema 8) numbers each visit in a new Visit column, keeps item notes and visit notes apart, and adds Tax, Shop Supplies, Misc Fees and Insurance Claim. Rows that share a number import as one visit with its line items; rows of an older file are grouped by date, odometer, engine hours, shop and category
- The JSON backup writes service visits with every line item (category, maintenance type, cost, notes, the inspection result and the repair it led to), every fuel column (fill time, engine hours, propane, kWh and charging, station, driver, payment, trip type, outside temperature and trip computer), the DEF entry type, and where each odometer reading came from
- A MyGarage CSV or JSON import updates the odometer and engine hours from its fill-ups, service visits and DEF records, one reading a day, without taking over a reading already there, and refreshes the analytics
- A repeating reminder from an old (v2) backup keeps the due date and mileage it was exported with, instead of counting a new interval from the import
- Imported odometer and hours readings drop their "[AUTO-SYNC ...]" note and import as manual, LiveLink or webhook readings, so a fill-up or delete on this instance no longer treats it as its own reading
- A JSON restore brings in tires, brakes, maintenance rules and the vehicle's supplies, each only when the vehicle has none of that kind yet, and says so when it skips one. A section with a bad row is refused whole, with the row named
- A JSON restore raises the low-tread and brake reminders its tires and brakes call for straight away, instead of at the next morning's check
- A restored recall that the NHTSA check already brought back takes the backup's resolution and notes, unless the one here has its own
- A service CSV whose rows of one visit disagree on the date, shop, odometer, fees or another visit column refuses that visit, naming the column and two of the rows, instead of taking the first row's values. A sheet with one Notes column instead of Item Notes and Visit Notes can still have a different note on each row
- The JSON import is rate limited like the other imports
- The import message lists the new sections, reusing the app's translated list titles where there is one, and its reminders line reads Reminders instead of Maintenance (from reminders)
- Shared LiveLink parameters get readable names, such as "Coolant temperature", "Engine RPM" and "Odometer (Torque)", instead of their key title-cased. Migration 139 (not FATAL) renames the ones still on their old automatic name, Torque's "Kff1238"-style ones included, and never touches a name you set
- Torque's two L/100km economy parameters read "(L/100km)", like their unit
- Durations in LiveLink (trips, sessions and the live session timer) follow the selected language
- Fitting a tire set again the same day with a lower odometer or hour meter no longer lowers that day's reading. To fix a mistyped fit, Edit the mount period of every tire in the set; the day drops only once the last one is edited
- The Garage page hides Insurance and Taxes at $0, like DEF and Financing
- The garage monthly trend is the last 12 calendar months, zeros included; a record dated in a future month counts in the totals but not the trend
- The hours economy trend's average, which the vehicle PDF's Hours Economy card shows, includes towing tanks like its chart
- UK gallons, quarts, fl oz and MPG are labelled (UK); US labels don't change
- The supplies list names the unit of its average cost, like the cards ("$5.00/qt")
- The vehicle PDF's cost per distance card puts the scale in its label ("Cost Per 100 km"), like the screen
- English text uses US spelling (kilometers, recognizes)
- The phone tab bar fits a phone: Home, Calendar, Supplies, Analytics and More, which opens Contacts, Insurance, POI and Settings
- On a phone, the vehicle page has Log Service, Add Fuel and Reminder buttons beside Actions, like the desktop row
- Accent text and icons are readable in all six accents, light and dark, at 4.5:1 contrast
- The Reports tab has one Select year for the Annual Cost Summary, Tax Deduction Report and All Records CSV. All Years only applies to the CSV, so the two yearly PDFs wait for a year
- **BREAKING (API):** `GET /api/analytics/vehicles/{vin}/tires` renames the readiness counts `can_report_distance` to `can_report_usage` and `needs_reading_odometer` to `needs_reading_usage`
- **BREAKING (API):** `GET /api/analytics/garage` `monthly_trends[].total` no longer includes insurance, and `monthly_trends` always lists 12 months (still empty with no vehicles)
- French translation brought up to date and revised for French typography and vouvoiement (#211)
- **BREAKING (API):** tax records use type codes (`registration`, `registration_tax`, ...) instead of display names; the old names are still accepted on input (#211)
- Export downloads are named Year_Make_Model with unknown parts skipped and spaces as hyphens, falling back to the nickname
- The garage PDF's Operating Cost is now Running Cost (service, fuel and DEF), matching the Analytics page

### Removed
- The Files settings for max upload size, allowed photo types and allowed attachment types, and the `date_format`, `distance_unit` and `fuel_unit` settings. None of them ever did anything. They are no longer seeded and the settings API refuses them (422); rows already stored stay and do nothing. A browser still running the old page gets a 422 when it saves the Files tab, until the page is reloaded
- The `MYGARAGE_RECALL_CHECK_INTERVAL_DAYS` environment variable, which nothing read. The interval is the Recall Check Interval setting
- `duplicate_of` on the reminder API response. `GET /api/vehicles/{vin}/reminders/duplicates` returns the same groups, and is what the app reads
- `mount_period_id` on tire readings in the API, which only older readings carried
- The unused NHTSA service bulletin lookup, whose address no longer exists.

### Fixed
- Garage analytics stops counting a sold vehicle's insurance on its sale date, even when its policy was never ended
- DTCs from a WiCAN are recorded over MQTT as well as HTTPS, and only codes shaped like a DTC are kept
- The new-device notification is sent when a WiCAN is discovered
- Replayed and SD-backfilled readings no longer replace a newer latest value, pull a drive's end back, or reopen drives wrongly, and they are rate-checked against their own time
- A device clock set in the future no longer freezes a latest value
- An SD-card drive that overlaps an open drive is kept, and no closed drive is written inside an open one
- A drive that starts where the previous one ended no longer counts their shared reading twice
- A drive starts from the newest odometer reading
- A drive waiting to be reopened is no longer ended again at the current time when the ECU goes offline
- A drive a WiCAN uploads from its buffer is recorded as a drive of its own, from its readings, instead of joining or holding open the drive in progress
- A car creeping under 5 km/h, or a parked car whose odometer reading has moved on, no longer opens a drive
- A threshold alert no notification service accepts retries once per cooldown instead of on every reading, so a notification outage no longer stalls MQTT ingest
- A `nan` or `inf` MQTT reading is dropped instead of failing every publish (SQLite) or being stored (PostgreSQL)
- A WiCAN frame with no usable value or only codes no longer marks the ECU online
- A disabled WiCAN's HTTPS uploads are no longer stored, and an HTTPS telemetry upload clears a pending offline and marks the ECU on
- An unlinked HTTPS WiCAN stays online between boots, so onboarding no longer sends a false offline alert
- Units a WiCAN declares over HTTPS apply to mixed-case keys, and a unit that names a class (rpm, km/h) wins over the class declared with it
- A vehicle with a WiCAN and a sensor takes its drive status from the WiCAN, and is online when any of its devices is
- Changing a device's vehicle ends its open drive at the last movement, and the old vehicle's movement state doesn't carry over
- An offline alert for a vehicle with no year, make or model no longer reads "None None None"
- One device of an unknown kind no longer stops the offline check for every device
- A topic the broker refuses on connect no longer drops the MQTT connection
- Two preset applies at once answer 409 instead of 500
- A session CSV export keeps a zero instead of leaving the cell blank
- Device labels and topic-map parameter keys are trimmed, so a key of only spaces no longer registers a parameter named `_`
- The odometer unit and parameter selects go back to the device's value when the change is refused
- A sensor's block no longer says "No recent readings" while it loads or when loading fails
- The nightly telemetry prune logs the rows it actually deleted, once
- A threshold alert is sent in the background once its reading is stored, so a slow notification service no longer slows LiveLink ingest
- Two devices on one vehicle no longer rate-check each other's readings: each reading is compared with its own device's last one
- A drive's details list every parameter it recorded, and count only its own device's readings inside its own window
- A vehicle's LiveLink status no longer comes from a device that's switched off while an enabled one is linked
- The manual SD pull answers 404 for a device that doesn't exist, instead of an empty result
- On PostgreSQL, created and updated times the database stamps itself are stored in UTC whatever the server's timezone, and earlier ones are converted once (migration 134)
- A setting's updated time, including the computed timezone entry, and an address book entry's last-used time are stored and served in UTC instead of the container's local time
- The PDF header shows the household's date and time with its real zone (GMT, CDT and so on) instead of the container's clock labelled CST
- The PDF footer's report ID and an imported insurance policy's "Auto-imported on" note use the household's date, not the container's
- The PDF footer shows the running version instead of v2.21
- The "Report Generated" time in the service history, sale, cost summary and tax PDFs is the household's, like the header, instead of the container's clock
- Auto-fill from last drive on the fuel form reads the fill-up time in the household's zone, so it finds the drive that just ended instead of missing it (west of UTC) or offering one that ended after the fill-up (east of UTC)
- Backup and database times in Settings > Backup no longer read hours off when the container has a timezone set
- A fuel or DEF price typed per gallon comes back as typed: a UK 6.000/gal no longer reads 6.001, a US 3.999/gal no longer 3.997
- A tire reading dated after the tire's retirement is refused, and so is a retire dated before the tire's newest reading
- Deleting a tire reading no longer takes the odometer or hour meter of a same-day retire or dismount of that tire with it
- Deleting a tire or moving a mount period's date keeps the odometer or hour meter another tire or mount period recorded that day, instead of leaving the day without it, and deleting a tire reading falls back to a same-day mount or dismount figure
- The tread chart in Analytics draws one line per tire, so a stored set of identical tires no longer draws as one; tires with the same label get their DOT code, or #2, #3
- Two readings of a tire on one day are ordered by entry everywhere, so the wear projection no longer reads the older one as the newest
- A tire can only have one pending low-tread reminder. Migration 140 (not FATAL) marks any extra ones done, keeping the oldest
- An outside temperature typed in Fahrenheit comes back as typed (72.2 F no longer reads 72.1)
- OBC and window sticker fuel economy keep four places in L/100km, so a typed MPG comes back as typed (a 58 MPG sticker no longer reads 57.9)
- A propane tank size and a trailer's dimensions and GVWR keep a third decimal place, so a value typed in pounds or feet comes back as typed
- A supply quantity typed in US fl oz is stored exactly: 1.00 fl oz no longer reads 1.01, and buying 32 fl oz then logging 32 uses of 1 fl oz leaves none on hand instead of a shortage
- A supply's history dates an adjustment logged near midnight on the household's day, so it no longer sorts before that morning's purchase with a false negative balance or shows the UTC date
- On SQLite, every number is rounded to its column's places when it's written, as PostgreSQL does, so a tank's fuel economy no longer takes in the previous full tank's fuel and the widget's MPG no longer drops its oldest tank when the odometer was typed in miles
- On SQLite, an import that skips duplicates now skips a row matching a stored one at the column's places (1234.56 h against a stored 1234.6 h) instead of adding it again
- A value exactly halfway between two of its column's places, like 1.005 in a cost, rounds up on both databases; PostgreSQL could store 1.00
- Fuel economy per tank, its averages, the Analytics figures and the OBC suggestion from a drive are worked out to four places in L/100km, the precision it's stored at, instead of two
- A CSV export in km/L carries six decimal places, so economy past 31.6 L/100km (under 3.16 km/L) re-imports as it was
- The homepage widget counts a mileage reminder overdue as soon as the odometer passes it, like the dashboard, instead of up to 1 km later
- Deleting a vehicle with odometer or engine-hours readings synced from its fuel records or service visits no longer logs a SQLAlchemy warning
- The Service due and Service overdue switches in Settings > Notifications work; reminder notifications went out whatever they were set to
- Reminder notifications follow the same due status as the reminder list. Before, only a smart reminder got a heads-up, and only inside a week, and a target the reminder's type didn't check (a date reminder's distance target) never sent a notification
- Archived vehicles no longer send reminder notifications
- A reminder notification that no provider delivered (none set up, or every provider failed) is no longer marked as sent, so the next check tries again
- The notification bell lists the same overdue and due-soon reminders the vehicle's due counts show; one due soon by its distance or hours share was missing
- The calendar shows a reminder's due status, with a Snoozed chip for a snoozed reminder instead of On Track or Due Soon, and its urgency matches the chip
- A reminder due soon with no expected date (no driving rate to project one from) shows on today on the calendar, marked estimated, instead of not at all
- Low-tread reminders follow their tire: dismounting it dismisses the reminder, retiring it completes it, a rotation or set fit renames it to the new corner or closes it, and deleting the tire dismisses it. A tire in storage raises none. On the tire's next save (a reading added, edited or deleted, an edit, a restore, a retire, a mount, a rotation or a set fit), an older "(in storage)" reminder is dismissed if the tire stays off the vehicle, completed if the tire is retired or goes back on above the minimum, and becomes that corner's reminder if it goes back on still below the minimum
- The reminder list's type chip shows a translated label instead of the stored value (such as "smart")
- Overdue reminder, insurance and warranty expiry notifications no longer skip a day when the daily check starts a moment earlier than the day before, or on the day the clocks spring forward
- A 0 km reading and a $0 amount export as 0 instead of blank, in every CSV and the JSON backup, and import back as 0
- The fuel CSV import reads every column its export writes: fill time, towing, station, driver, payment method, trip type, trip duration and the charging columns
- Importing the same JSON backup twice no longer doubles its notes and old reminders
- A row already stored twice no longer errors on import (engine hours, warranty, tax and notes CSVs)
- A note with no title imports, and one with no content says so
- A blank premium frequency in a backup imports as none instead of failing the policy
- A backup figure that isn't a number (a fuel, DEF, odometer, service or hours reading, volume or price, or an old reminder's due mileage or interval) names its field, and a due mileage too large to store says why, instead of "could not be imported"
- On PostgreSQL, an imported value longer than its column says so instead of a generic error
- A CSV cell typed with a quote before =, +, - or @ comes back as typed, instead of losing its quote on import
- An imported service visit's total matches its stored items and fees when an amount has fractions of a cent
- Re-importing a service CSV skips a visit whose item description has leading or trailing spaces instead of adding it again
- A backup restores a spot rental bill dated outside the stay, which editing the rental's dates can leave, instead of refusing the rental
- A reading or volume converted from miles or gallons is stored at the column's precision, so SQLite and PostgreSQL hold the same figure
- A fuel CSV price that isn't per volume (per kWh, per weight or per tank) is written by its basis instead of as a price per gallon or litre, and comes back with its basis
- A fill-up saved with a driver who isn't a user answers 422 "driver_user_id: no such user". Before, it was a 409 that read as a duplicate, or on a SQLite install older than 2.27.0 the id was stored as is
- On a SQLite install older than 2.27.0, deleting a user clears them as the driver on their fill-ups, as every other install already did, and migration 138 (not FATAL) clears the ones already left behind
- A recall component up to 200 characters saves on PostgreSQL, which refused anything past 100 and failed the whole NHTSA refresh (migration 137, not FATAL)
- A vehicle keeps one active row per DTC code: a device report that races another report or an import updates the row that got there first, and an import that brings a second active copy skips it and says so
- A DTC import never adds a second active copy of a code, even where migration 137 couldn't build its index
- An old (v2) backup's reminder is only skipped as a copy of a reminder you made, never of a maintenance rule's, a tire's or a brake's
- A Torque parameter's storage interval is honoured, as a WiCAN's is, so one with an interval set stores fewer history rows from now on
- A Torque device can no longer read `TORQUE_ODOMETER` as miles: the API refuses odometer unit `mi` with it, and Device settings disables the unit while it's the odometer, with a hint saying why
- Saving or deleting a service visit, or adding or deleting one of its items, is all or nothing: the odometer and hours readings and reminder updates it makes commit with it, and if one fails the whole change fails
- Sign-in can only be set to SSO while SSO is on with an issuer URL and client ID, and SSO can't be turned off or lose either while sign-in uses it: the settings API, the SSO config and a settings restore all answer 409
- A refused or malformed settings restore no longer leaves a stray safety backup, restoring or uploading a file that isn't a settings JSON object answers 400 instead of 500, and settings safety backups made in the same second no longer collide
- The settings API's `encrypted` flag says whether the key is a secret, for every key. Before, some plain settings read true
- The receipt parser reads the units printed on the receipt and converts gallons, miles and price per gallon itself, and leaves a value blank when its unit is unclear
- The receipt parser leaves a zero or negative odometer, volume or price, a negative cost or kWh, a value too large to store, and a per-kWh price blank, and a field of the wrong type or an overlong number no longer fails with a 500
- A repair can only be linked to an inspection on its own visit: any other link is dropped on save, unticking or removing an inspection clears its repairs' links, and migration 142 (not FATAL) clears the stray links already stored
- DTCs P251D, P251E and P251F (PTO engine shutdown circuit) are warnings, not critical, and migration 141 (not FATAL) moves their stored definitions and the vehicle DTCs still marked critical
- A $0 record counts in the analytics counts, averages and months; only a missing cost is left out
- The vehicle PDF prints $0.00 for a $0 cost per distance instead of N/A
- An open form keeps the units it opened with when they change in another tab or on the vehicle, and no longer closes and loses its draft when the vehicle's distance unit changes
- The vehicle specs editor keeps your draft when the vehicle refetches or the units change while it's open
- Tire, brake, service visit and vehicle numbers, the fuel form's outside temperature and the notification settings read a comma decimal instead of dropping the value, text that isn't a number shows an error instead of saving a blank, and a 21.25 outside temperature no longer blocks saving the fuel form
- The notification numbers and SMTP port only save a value inside their range and say the range when one is outside it, the settings don't save while one is, a model year like 1850 is refused, and auto-archive days refuses 12.5 instead of saving 125
- Switching vehicles while the page is still loading no longer shows the previous vehicle's details on the new one, or saves them to it
- The station and vendor searches no longer say "No matches" before the search has answered, and a failed search says so
- Screen reader and keyboard fixes: the station, vendor and line item suggestions are comboboxes you can arrow through, drawers take focus on their first field even when kept mounted or when their fields load late, the device token dialog traps focus and closes on Escape, window sticker and sign-up errors are alerts tied to their fields, the phone More tab says when you're on one of its pages, and icon buttons, report downloads, family cards, DTC notes, the vendor clear button, and the LiveLink, Torque and tire controls have names that say which one
- Two backups uploaded or created in the same second no longer overwrite each other, and a backup never writes over an existing file
- Deleting a service visit, a vehicle or a user also deletes the attachment files and rows that belonged to it, including receipts for supplies kept for a deleted vehicle
- Analytics no longer shows numbers from before an edit for up to 10 minutes
- Deleting a user takes their vehicles off shared insurance policies the way deleting a vehicle does, so the premium drops by their share instead of still counting it
- On an insurance policy, a server error on the notes or on a covered vehicle's type, premium share or deductible shows under that field instead of a generic save error
- A server error on the odometer unit, an EV charging field or a supply barcode shows under that field instead of a generic save error
- On a fill-up, an error on the driver or the OBC trip duration shows under that field, and a server error on one of the checkboxes shows the save error instead of nothing
- Logging a supply purchase shows errors on the date, supplier and part number under the field (an empty date says it's required), and a server error on a recall's resolved checkbox shows the save error instead of nothing
- A vehicle with no NHTSA recalls no longer counts as an NHTSA outage, which made the scheduled check ask again every night.
- An X.1 date older than the current inspection cycle no longer makes the reminder years overdue.
- A recall source is only marked checked when a vehicle asked it and the check got through, including a RappelConso maintenance page and a vehicle that errored.
- POI search through OpenStreetMap no longer comes back empty: the Overpass servers refused requests without a MyGarage User-Agent, and a hung server no longer holds up the search (#273).
- Maps show their tiles again: the service worker was re-fetching OpenStreetMap tiles and the CSP blocked them, leaving a grey square (reported in #271, thanks @dpruddel).
- The registration certificate upload checks the vehicle key before using it in a file path, like the photo and window sticker uploads, and the key checks no longer let a trailing newline through.
- The calendar no longer shows archived vehicles' reminders, warranties and service history
- The service history PDF exported from archived vehicles printed USD instead of your currency
- Search terms, names and other request values are stripped of control characters before they're logged, so they can't forge log lines

### Security
- A sign-in token with no expiry, or with one that isn't a finite number, is refused instead of never expiring (a text expiry used to error)
- Secret settings are encrypted at rest: AES-256-GCM, 17 keys, and a keyring that supports key rotation (see the Upgrade note)
- The Google Places, Yelp and Foursquare API keys are masked in `GET /api/settings` like the other secrets
- Sending the `********` placeholder back never overwrites a stored secret, even one that can't be decrypted, and the POI provider and LiveLink forms now honour it too instead of saving it as the value
- Settings shows a banner naming the secrets that can't be decrypted, or saying the settings key is unavailable
- Settings backups (now version 2.1) carry secrets as ciphertext, and full backups carry the database's ciphertext; neither holds `settings.key` or `secret.key`, so a new host needs the key copied over or the secrets re-entered, plus one sign-in
- A settings restore skips any secret no configured key opens, keeps its current value and names it in the restore's warning, and re-encrypts one under an older key still in the keyring
- Creating or restoring a backup answers 503 and writes nothing while a secret is stored unencrypted and no key can encrypt it, and the Backup tab shows the fix
- Database error messages and the debug SQL echo no longer include bound values, so a failed settings write doesn't log the secret
- Validation error logs no longer include the rejected input, and a 422 body leaves it out for fields named like a password, secret, token or key
- POI provider key masks show `********` instead of the key's first 8 characters
- A secret setting's default value is logged as `<secret>` when it is seeded
- LiveLink ingest only takes a device of its own kind: a WiCAN upload or topic naming a sensor or a Torque phone, or a Torque token sent to the WiCAN endpoint, is refused, and a new topic map naming a device that isn't generic MQTT answers 422
- An SD pull checks the device address is still private when it connects, not only when it was saved, and skips it if not
- Map markers are served by MyGarage itself, so maps no longer contact cdnjs.cloudflare.com, and it's out of the Content-Security-Policy
- OIDC token, JWKS and userinfo requests fetch the URL the SSRF check validated, not the raw string
- OIDC logs no longer include the full state, a raw exception or a provider URL

### Build
- Python 3.15 in the Docker image, CI and `requires-python`
- Bun 1.4.4; type-checking runs `bun check` instead of `tsc`
- Backend dependencies bumped, including fastapi 0.162.0, granian 2.8.7, pydantic 2.14.2, sqlalchemy 2.1.6, starlette 1.10.0, asyncpg 0.32.0 and pandas 3.1.0
- Frontend dependencies bumped within range, including react 19.3.1, vite 8.3.5, vitest 5.0.5, eslint 10.14.0 and Playwright 1.64.1
- `python-dateutil` held below 3 (pandas breaks on its 3.0 timezones) and `pymupdf` below 2 (2.0 pulls in onnxruntime)
- The PDF code imports `pymupdf` instead of its old `fitz` alias
- CI: actions/setup-node 7.1.0

## [3.9.0] - 2026-10-18

### Upgrade note

Back up before you upgrade from 3.8.0. Migrations 125 to 131 run on the first start, and two of them, 126 (tire hours) and 129 (reminder start readings), are FATAL: if either fails, MyGarage refuses to start.

Make a full backup from Settings > Backup > Create Full Backup, or as an admin call `POST /api/backup/create-full`. Don't copy the database file while MyGarage is running: a live SQLite database in WAL mode can copy incomplete.

This release also carries the security fixes listed under Security below, so upgrade even if you don't use tires, brakes or reminders.

Migration 125 corrects the built-in DTC descriptions and 130 moves stored Torque Pro readings to their real names. Neither needs anything from you.

### Added
- A Brakes tab beside Tires tracks pads, shoes, rotors and drums per corner, brake jobs, and a wear estimate for each corner (#202)
- Each axle gets a brake pads low reminder when a corner is due soon or worn out, closed by a brake job or a healthy measurement
- After a tire rotation or set fit, the Tires tab offers to log brake measurements while the wheels are off
- SSO settings have a Callback URL field, so `oidc_redirect_uri` can be pinned from Settings
- Tires on a vehicle that tracks engine hours use the hour meter: mounts, dismounts, rotations, set fits and readings take hours, and hours on the tire and the wear estimate are worked out in hours (#217)
- A vehicle that tracks both distance and hours records both on each tire event, the second one optional, and its tire figures stay on distance
- Tire readings can be edited from the tire's history: fix a wrong date, tread, pressure or note, or add an odometer or hour meter reading later
- A tread gauge reading in inches (0.346) typed into a 32nds field is read as 32nds (11/32)
- Common Torque Pro extended PIDs, such as OBD adapter voltage and turbo boost, have readable names

### Changed
- CI splits the test suites across parallel runners (shared-workflows v1.7.0)
- `/api/auth/users/count` returns `has_users` only
- The SSO setup guide is no longer Authentik-specific, and lists Rauthy as a supported provider
- An API update to a service visit that leaves out a line item's `supplies_used` keeps its supply usages; send `[]` to remove them
- An API update to a service visit also keeps the other line-item fields it leaves out; send null to clear one
- The API refuses (400) a line-item link to an item outside its visit when updating a visit or adding a line item, and ignores one when creating a visit
- The API refuses a line item that links to itself
- Manufacturer-specific codes (P1xxx, B1xxx and so on) no longer show one maker's meaning; the DTC card says the code is manufacturer-specific
- The tire API refuses (422) an odometer on a vehicle that doesn't track distance, and engine hours on one that doesn't track hours
- Low-tread reminders show the tread and the minimum in your units, in the reminder list and in the notification, instead of a note in millimetres
- The settings API refuses (422) a key that isn't a known setting, including the ones the app keeps itself and the `livelink_*` keys, which have their own routes. It also checks the values a reader would crash on, such as the telemetry retention (30 to 365 days)

### Removed
- Sign-in for accounts still on a pre-Argon2 (bcrypt) password hash. bcrypt hasn't shipped since at least v2.14.0, so such accounts couldn't sign in anyway. An admin resets the password, and the log names the account

### Fixed
- A LiveLink telemetry retention of 0 or less, saved through the settings API or a settings restore, made the nightly prune delete every stored reading. Both refuse it now, and below 30 days the prune deletes nothing and logs a warning
- A settings restore stores a hand-edited number or true/false instead of failing on PostgreSQL, and skips a value the settings API would refuse, with a warning
- Alert lines on percent readings that can pass 100, such as volumetric efficiency and fuel trims, are no longer refused; the 0 to 100 limit stays on propane, battery and other fill-like readings
- Completing a reminder whose stored maintenance type isn't a known one (a hand edit or an old restore) no longer errors; the type comes from the title
- A LiveLink reading name longer than 100 characters no longer fails ingest on PostgreSQL
- Photos and scanned PDFs can be read: the image now ships the Tesseract OCR engine (English), which it never had, so a scanned insurance declarations page, a window sticker photo and a fuel receipt photo no longer come back blank. Before this only PDFs with a text layer could be read
- The OCR status endpoints report Tesseract as available only when the engine itself is installed, not just its Python wrapper
- Torque Pro's one-digit PIDs (`kc`, `kd`, `k5` and the rest) are stored as Engine RPM, Speed, Coolant and so on instead of `KC`, `KD`, `K5`, and what's already stored moves over, with older trips' speed, RPM and coolant filled in (#223)
- Toasts no longer cover a drawer's buttons on tablets and desktops (bottom-left, top-left while a drawer is open), and sit above the tab bar on phones
- Small supply amounts (a few mL in L, qt or gal) no longer show as 0.00, and supply amounts follow the selected language
- With sign-in off, creating a user and resetting a password no longer error after saving, the family pages no longer error, and Share is hidden on the vehicle page
- Test Connection in the SSO settings works with sign-in off
- Uploading a window sticker again fills only empty fields, so your edits stay; turn off "Keep the values already saved" to replace them
- A failed window sticker upload no longer deletes the sticker already saved, and a sticker whose text can't be read says so
- Fuelio, Drivvo, Tesla and Auto-detect imports ask which odometer unit and decimal style the file uses, instead of assuming kilometres and dot decimals
- Importing a vehicle's JSON export brings back its engine-hours readings, and the import summary lists DEF, engine hours and insurance too
- A reminder on a vehicle that has barely moved no longer breaks the reminder list, the due counts, the calendar or the daily reminder notifications
- A tire with almost no tread wear between two readings no longer breaks the tire list, tire analytics or saving a tire; it shows the distance left without a wear date
- A LiveLink HTTPS upload with a timestamp offset is stored in UTC instead of being dropped (PostgreSQL) or shifted (SQLite)
- Diagnostic trouble code descriptions were wrong from about P0126 on (P0300 read "Cylinder 12 Contribution"); the built-in list is now 9,341 correct generic codes, fresh installs get it, and existing installs are corrected on upgrade
- Codes recorded before the list was installed get their description, and codes recorded with the old wrong text are corrected
- The DTC tab's Cleared and All filters show cleared codes, and the category shows as a readable label instead of the raw value
- A repair added together with the inspection that found it stays linked to it when the visit is saved
- Editing a visit to add a failed inspection and point an existing repair at it no longer fails to save, and a repair moved off an inspection you remove keeps its new link
- Drivvo imports read a Mileage column in the unit you pick, and find columns whatever their capitalisation
- A Fuelio, Drivvo or Tesla import with a row that has more cells than headers no longer fails the whole file
- A JSON backup row with a missing or bad date says so instead of "could not be imported"
- A window sticker delete that fails keeps the sticker file
- Clicking an authentication mode no longer switches to it. Each mode has a Switch button that asks first, and Switch to SSO waits until an issuer URL and client ID are saved
- The SSO settings save with a Save button instead of on every keystroke, and a bad Callback URL shows its error under the field
- Turning sign-in off drops the signed-in session in that browser at once. Other open tabs catch up when you return to them, checked at most once a minute
- Signing in to an account whose stored password hash is damaged answers 'Incorrect username or password' instead of an error, and costs the same time as any other miss
- Changing the password of an account that only signs in through SSO answers with a clear message instead of an error
- A signed-out page load no longer logs an ERROR line
- SSO sign-in through Rauthy no longer logs a SecurityWarning about the EdDSA algorithm name, and providers that use the newer Ed25519 name work too
- The Callback URL refuses invisible characters, an address with no host, and a port that isn't a number
- Tires on an hours-only vehicle no longer ask for an odometer, and the hour meter typed there no longer ends up in hidden odometer readings
- Hour meter readings typed into a tire's odometer before this release stay in the vehicle's odometer history; turn on distance tracking for the vehicle to see and delete them. They stay on the tire's mount periods and readings too, where Edit on the period or deleting the reading clears them while distance tracking is on
- An hours-only vehicle no longer gets odometer milestone notifications
- Clearing the date in a tire dialog asks for a date instead of failing with an error
- A past mount period can no longer run past the day its tire was retired, and a tire can't be retired before the end of its mount history
- The hours list shows a reading a tire recorded as Tire instead of Manual
- A tire reading logged after a higher one the same day no longer lowers the vehicle's odometer or hours for that day, and deleting a tire reading leaves the day at the highest reading still on file
- A reminder you make counts its progress bar from the readings on file when you made it, so a reading added or corrected later that day no longer holds the bar at zero or hides it (thanks @Drisicato, PR #216)
- Importing an old (pre-v3) vehicle backup counts a repeating reminder's mileage from the vehicle's odometer instead of saving the interval as the due odometer, keeps a one-time reminder's due date and mileage, and brings completed reminders back as done; a mileage-only reminder with no odometer reading to count from is reported instead
- A tread or pressure reading dated before a newer reading of the other kind now updates the tire's tread or pressure
- Torque Pro readings show their units, and intake manifold pressure no longer shows as a temperature

### Security
- POI provider settings are admin-only
- SSO link and sign-in tokens moved out of the URL query, and the link token out of the app's logs
- Signing in with an unknown username, an SSO-only account or an account still on a bcrypt hash now takes as long as a wrong password
- SSO logs a warning, once per start, while `oidc_redirect_uri` is blank (see SECURITY.md)

## [3.8.0] - 2026-10-04

### Added
- Fifth wheel and travel trailer cards show the tow vehicle and average propane use per month, in the slots where motorized cards show the odometer and fuel economy
- Financing tracking for lease and loan payments and upfront fees, with a Financing tab and cost analytics
- Admins can allow an SSO account to relink after its identity-provider account was re-created, from the member card; `tools/oidc_allow_relink.py` does it when the only admin is locked out
- `MYGARAGE_TRUSTED_PROXIES` and `MYGARAGE_CLIENT_IP_HEADER`: behind a reverse proxy, rate limits and audit logs see the real client instead of the proxy
- The Backup tab shows a full restore waiting for the restart, and can cancel it
- Pending reminders are listed by how soon they're due, and each shows whether it's overdue or due soon, with a progress bar and what's left (#192)
- Supplies: search, filters, sort, grouping, a list view, out of stock highlights, and log purchase and adjustment from the card (#191)
- Supplies: category suggestions in the supply form (#191)
- Supplies: pick a volume unit per supply (mL, fl oz, qt, gal, in US or UK flavour); changing it affects display only (#191)
- Malay language (#198) and Italian language (#201)
- Malaysian Ringgit (MYR) currency (#197)
- Toll tags: pick a country, then its toll system (United States, Malaysia and now Italy); Other saves the name you type

### Changed
- Vehicle cards and the vehicle hero flag reminders due within 30 days, by date or by projected mileage and hours, instead of every pending reminder; the fleet strip's count is the sum of those badges
- The notification bell warns about mileage and hours reminders projected to come due within two weeks, not only dated ones
- PostgreSQL money columns widen to hold the new maximums; the migration is forward-only and rewrites no data
- A full backup restore finishes when MyGarage restarts: it checks and stages the backup, and the next start saves a safety backup of the data it replaces, then swaps the backup in before opening the database, so an older backup is migrated on that start
- A mileage or hours reminder with no recent driving rate to project from counts as due soon once it's 90% of the way to its target (#192)
- Note: volumes UK users logged as quarts were stored as US quarts and stay as stored; a picked unit applies from now on (#191)
- A new toll tag no longer starts on EZ TAG; the country is preselected from your currency or language when only one fits
- `MYGARAGE_DATABASE_URL`'s path is now URL-decoded, so a literal `%` in it must be written `%25`

### Deprecated
- The spending-anomaly `message` field in the analytics API is deprecated; the app builds its own sentence from `amount`, `baseline` and `deviation_percent`

### Fixed
- A supply's average unit cost is per quart for imperial users; it showed the price of a litre next to quarts, and the label now names the unit (#191)
- Overdue reminders always surface on the calendar as "Overdue" on today, whether tripped by date, mileage, or hours; before, a mileage-overdue reminder sat months out as on-track or vanished outside the fetched window (#195)
- Calendar reminders not yet due sit at the earlier of their hard date and usage projection, matching the reminders list; a snoozed reminder already due moves to the day the snooze ends instead of disappearing
- The notification bell names the mileage or hours target that tripped a reminder, with the current reading, instead of only a date; the unread badge no longer swallows clicks meant for the bell (#195)
- Theme and accent apply before first paint in production: the CSP now allows the shell's inline script by hash instead of refusing it
- The smallest font subset was inlined as a data: URL and refused by the CSP; fonts are always emitted as files
- The dashboard sort trigger read "Sort: Sort by Name"; the order is now "Name" in every language, and the French trigger is translated
- French relative dates ("3 months ago") are in French (#203)
- Recall "Resolved" and document "Uploaded" dates rendered as "Invalid Date"
- Garage analytics 3- and 6-month average lines skip months with only insurance or financing instead of counting them as zero
- CSV, JSON and third-party imports refuse the negative, out-of-range and NaN values the app itself refuses, instead of storing them
- Clearing a service visit's vendor, odometer, engine hours, notes, claim number or fees on edit now saves instead of keeping the old value
- Editing a toll transaction's date now saves; the new date was silently dropped
- Editing a fill-up with an HH:MM trip duration no longer fails; only new fill-ups accepted that format
- A warranty with no end date no longer gets today's date when opened and saved, and its end date and mileage limit can be cleared
- Setting a toll transaction back to "None (manual payment)" now unlinks its toll tag
- Clearing a field when editing a fill-up, DEF or propane record now saves instead of keeping the old value; a fill-up still needs a reading and a fuel amount
- Editing a reminder clears its notes when emptied and drops the date, mileage or hours target its new type doesn't use; a smart reminder switched from mileage to hours no longer fails
- Clearing a field on edit now saves for spot rentals, address book entries, DTC notes, user names and relationships, documents, notes, photo captions, LiveLink device labels and parameter display settings
- A null for a required field through the API is a validation error instead of a server error or a silent skip
- Opening and saving a spot rental keeps its total, and the nightly suggestion covers every night of the stay
- Opening and saving a spot rental billing entry keeps a hand-adjusted total
- A toll transaction's amount can no longer be emptied on edit
- The window sticker review saves only what you change, no longer crashes when the OCR missed a price, edits every field it shows and shows fuel economy in your units
- Clearing Exterior color in the vehicle details clears the colour the overview shows
- Saving vehicle settings no longer restamps the latest engine-hours reading with today's date or turns off hours tracking when stats fail to load
- Tax renewal dates, tax types and recall announce dates can be left empty or cleared
- Editing an address book entry keeps its custom category and where it came from
- Overwriting a reminder pack keeps its description and vehicle types
- The timezone can stay on the server default, and saving system settings no longer rewrites every setting
- Move Up and Move Down reorder the family dashboard
- A blank OIDC scope or claim setting uses the default instead of blocking sign-in, and the full-name claim setting takes effect
- A tire set can't be renamed to blank, a toll tag with an unlisted system can be re-saved, and a document needs a title
- Server validation errors show on the field they belong to instead of a generic banner
- Large amounts in forint, yen and other high-denomination currencies are accepted
- Currencies without cents, like yen, no longer show ".00" on amounts
- The toll CSV export, the insurance coverage CSV column and PDF charts no longer show "$" for other currencies
- A number too large to store gets a clear error instead of a server error
- Bulk archive keeps vehicles on the dashboard by default every time, not only the first time it opens
- An SSO sign-in can no longer take over an account linked to a different sign-in
- The member card shows which users sign in with SSO and drops the password reset that always failed for them; admins can still disable and delete them
- The last active admin can't be disabled, demoted or deleted
- Edit User names the SSO provider and locks an SSO user's name
- SSO account linking writes its audit row in the same transaction as the link, and an overlong User-Agent no longer fails audit writes on PostgreSQL
- A refused or failed SSO sign-in returns to the login page with a reason instead of a page of raw JSON
- The SSO test connection explains an issuer blocked as a private address and names `MYGARAGE_TRUSTED_HOSTS`, and asks for a full URL when the issuer isn't one, instead of failing with a server error
- A record holding a number outside today's input range (a LiveLink state of charge over 100%, a negative odometer, a model year before 1900) no longer breaks the page that lists it
- SSO users whose identity provider username has a dot or another character a local username can't have no longer get a server error after signing in
- An imported fill-up with an unknown price basis, charge level or charge location, or a webhook fill-up with an unknown price basis or fuel type, is refused instead of stored, and one already stored no longer breaks the fuel list
- A record holding text longer or shorter than today's input rules, or an email at a local domain, no longer breaks the page that lists it
- Renewing an insurance policy with an empty field label, or completing a reminder with an empty or over-long title, no longer fails with a server error
- A currency setting the app doesn't support falls back to US dollars instead of crashing the fuel, DEF, propane and analytics cost cards
- The window sticker review shows option prices in your currency and number format, and its MSRP inputs name the currency
- A window sticker whose OCR text is longer than a field holds now saves, with the text cut to fit, instead of failing or breaking the vehicle page
- The window sticker review always shows the fuel economy and environmental rating inputs, so you can add what the OCR missed
- A form's field error now clears as soon as you edit that field, in the reminder completion, archive, add-to-policy, pricing, window sticker review and service visit forms
- Family dashboard members with the same position appear in the same order on the dashboard and in the family management dialog
- Adding or editing a POI provider with a missing or wrong-typed value, or saving a setting with a key longer than 50 characters, is a validation error instead of a server error or a silently stored value
- Adding, changing or removing a POI search provider in Settings now saves
- An address book email over 100 characters is refused instead of failing with a server error on PostgreSQL
- A full backup restore writes the database file MyGarage actually uses; with a file not named mygarage.db it left the live database alone and deleted its write-ahead log
- A PostgreSQL database URL with "sqlite" in its password or database name is no longer mistaken for SQLite
- A full backup restore no longer rewrites the database while MyGarage has it open, which could corrupt the restored data; a backup whose database is damaged or missing is refused
- A full or safety backup of a database whose path contains "#" or "?" archived an empty database instead of the real one
- A full backup restore leaves out, and logs, a photo, document or attachment that was a link to a folder or to a file outside the backup, instead of failing
- A gas station added on the Address Book page can be picked on a fill-up, and isn't copied into the vendor list (#194)
- A station added from a fill-up shows under Gas Station in the address book (#194)
- A place saved from the POI Finder shows under its Address Book category, and places it saved before show under theirs
- A gas station moved to another category in the address book stops being offered on fill-ups and can be picked as a vendor (#194)
- Picking a saved place in the fill-up station or spot rental location field no longer reopens the list (#194)
- Following the tow vehicle link on a trailer's Overview no longer also opens the tow editor (#179)
- Text on the tire cards can be selected and copied; tapping the card still opens its history (#179)
- Text on the address book cards can be selected and copied (#179)
- Selecting text in a calendar event, a family member header, a service visit row or the LiveLink widget no longer opens, toggles or navigates; calendar events open from the keyboard (#179)
- The family member card's action buttons work from the keyboard; Enter on one toggled the card instead
- Clicking a reminder in the calendar's month grid opens it, as in the upcoming list
- Calendar bulk selection works from the keyboard
- On the window sticker test page, Remove clears the chosen file instead of opening the file picker
- A vehicle, tire, service line, LiveLink device, topic map or reminder anchor holding a value the app doesn't recognise (for example from a restored backup) loads (the value shows as unknown or unset) instead of failing the page
- Saving over a reminder pack that names a vehicle type the app doesn't recognise drops that type and saves, instead of failing
- The vehicle page's type chip shows the translated type name (Fifth Wheel) instead of the raw value (FifthWheel)
- A LiveLink device that reports a blank firmware version no longer gets an update notice for every release
- Clearing a LiveLink sensor's name falls back to its device id everywhere, including the delete prompt
- A recall campaign number longer than 20 characters is refused instead of failing to save on PostgreSQL
- A LiveLink sensor name longer than 100 characters is refused instead of failing to save on PostgreSQL
- An NHTSA API URL setting saved with spaces around it is used without them, instead of breaking recall and TSB checks
- Recall checks work again where the stored NHTSA recalls URL is the full endpoint (an install from before v2.19.0, or the Integrations tab saved with the field blank); it's read as its base
- The vehicle page's header counts, reminders, and odometer and hours readings now refresh after a new reading, fill-up, service visit, tire change, vehicle import or a reminder completed on the calendar, instead of waiting for a reload
- A toll system name of only spaces is refused, and editing a tag normalizes known spellings like creating one does

### Security
- An SSO sign-in whose email matches an existing account asks for that account's password instead of linking it automatically
- With `MYGARAGE_TRUSTED_PROXIES` set, `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host` only count when they come from a trusted proxy
- The SSO sign-in start and callback are rate limited per client like password login, and a limited attempt returns to the login page with a reason

### Build
- Backend dependencies bumped: sqlalchemy 2.1.2 (with its asyncio extra), pyjwt 2.15.1, ruff 0.16.10 and pillow-heif 1.8.0.

## [3.7.0] - 2026-09-24

### Added
- LiveLink source modules: telemetry sources now declare their capabilities
- Generic MQTT sources, mappable from Settings with no code
- MQTT topic discovery for finding what a device publishes
- Create a LiveLink device from Settings
- Mopeka propane sensors: add each tank as its own device from its level topic, with the other readings' topics suggested from the broker; deleting one deletes its readings
- Propane tanks on the Live tab: one card per tank, drawn at its level in your accent colour, with its other readings beside it
- Alert lines per tank in Settings (level low and critical, battery low): they colour the tank, label it Low or Critical, and notify once per crossing, re-armed by a refill
- Each vehicle can set the unit its odometer reads (km or mi); its distances and speeds are shown and entered in it, while fuel economy and cost per distance keep your account setting. Account default keeps today's behaviour (#172)
- Dashboard order in Quick Settings: the dashboard opens in your chosen order on any browser; the sort menu still overrides it for the tab

### Fixed
- Fuel economy "excluding towing" no longer includes it: a towing tank was merged into the next tank, so its fuel stayed in the average
- Fuel economy averages are total fuel over total distance (or engine hours), not a mean of each tank's figure
- Economy averages leave out impossible tanks (a mistyped odometer or volume), as Analytics already did
- The Fuel tab keeps its "include towing" toggle for a vehicle whose every tank towed
- A vehicle tracked by engine hours can log a fill-up; every save was refused for a missing odometer
- Odometer milestones step every 10,000 of the vehicle's own unit; a vehicle shown in miles was congratulated on "62,137 mi"
- A request with NaN or infinity in a number field gets a 422, not a 500
- Quick Entry offers what the vehicle page does: a fifth wheel or travel trailer gets Propane instead of Fuel Up and no Mileage, a diesel gets DEF, and the Add Fuel shortcut opens the vehicle's own fill-up
- DEF can be logged on a vehicle whose second fuel is diesel; its DEF tab was read-only
- The propane form no longer shows "NaN" under the tank row before a tank size is chosen
- Money fields make room for the whole currency symbol: "PLN", "CHF" or "R$" no longer covers the amount
- The notification switches in LiveLink settings now gate their notifications; **Parameter threshold breaches** did nothing (migration 118 keeps any alert switched off the old way off)
- Removed `TelemetryService.store_value`, which was unreachable and raised `TypeError`
- Widened `livelink_devices.kind` so PostgreSQL accepts `generic_mqtt`
- The Inbound Webhooks hint no longer offers `?token=`, which is refused
- With sign-in off, a time format, language or currency saved from Quick Settings no longer vanishes in a development build
- Secrets (the Telegram bot token, Discord and Slack webhook URLs, TomTom and Google Places API keys) are no longer written to the logs

### Changed
- The vehicle card shows towing economy on its own line, the headline says "not towing" when a vehicle tows, and the recent figure reads "Last 3 tanks" (#181)
- The homepage widget's economy leaves towing tanks out, matching the vehicle card
- Telegram `/fuel` reads an odometer with no km/mi suffix in that vehicle's unit (it was kilometres), and its reply says how it read the numbers
- A disabled LiveLink device no longer has its status refreshed by status or battery messages
- **Enable LiveLink** now gates MQTT, Torque and SD-card backfill too: off, nothing is stored and no new device is discovered
- Installs already receiving MQTT or Torque data have LiveLink switched on at upgrade (migration 116)
- Search providers moved from Settings > Integrations to a button on **Find POI** (admins only); `/shop-finder` now opens Find POI
- Telegram fuel commands moved to Settings > Notifications > Telegram and fetch messages from Telegram, so no public address or webhook is needed; they are off while Telegram is off and answer only the chat ID set there
- Telegram fuel commands accept `/fuel`, so they work in group chats (where the bot answers only commands), and date a fill-up the day its message was sent
- Units, time format, language and currency moved from Settings > System to Quick Settings (the gear); Custom units open as a section there
- Non-admins see only their own settings: the Files, Notifications and Backup tabs are hidden, and System and Integrations show only their personal cards

### Removed
- `POST /api/v1/webhooks/telegram` (fuel commands are fetched by polling)
- The Debug Mode switch, which changed nothing (debug logging is the `MYGARAGE_DEBUG` environment variable)

## [3.6.0] - 2026-09-21

### Added
- Save a vehicle's recurring reminders as a pack and apply it to other vehicles; rename, delete or save a vehicle over one (#165).
- Change any interval while applying a pack, instead of editing each reminder afterwards (#165).
- Household insurance: one policy covers many vehicles, each listed beneath it with its own coverage type, premium share and deductible.
- Insurance page for the whole garage; a vehicle's Insurance tab shows the same policies with that vehicle in full.
- Renew a policy as soon as the notice arrives (it stays Upcoming until it starts), switch insurers, and review the history of prior terms with the premium change.
- Named fields on a policy or on one vehicle's coverage, with common labels one tap away, in an order you choose.
- Standard coverages per vehicle: a fixed checklist from bodily injury to roadside assistance, each with its limits, deductible and premium.
- PDF import attaches every vehicle on the declarations page that is in the garage, with its coverages filled in.
- JSON backups include insurance.

### Changed
- **BREAKING:** the insurance API moved to `/api/insurance/policies`; `POST`/`PUT`/`DELETE /api/vehicles/{vin}/insurance` and the per-vehicle `parse-pdf` are gone. `GET /api/vehicles/{vin}/insurance` remains with a new shape.
- Existing policies are merged at upgrade: rows sharing owner, provider, policy number, dates and frequency become one policy. Every vehicle keeps the numbers it had; if the full premium was typed on each vehicle, correct the policy total once.
- Insurance expiry sends one notification per policy, not per vehicle, skips policies covering only archived vehicles, and stops once the renewal is entered.
- Garage analytics counts insurance by billing frequency and date, per vehicle and per month.
- A transferred vehicle leaves the previous owner's policies.
- Insurance `test-parse` is admin only.
- **BREAKING:** a vehicle's `coverage_limits` text is replaced by `coverages`. Existing text is converted at upgrade: recognised lines become coverages, priced leftovers become named fields, the rest stays in that vehicle's notes. Check each policy once afterwards.
- Policy cards show every figure as a label above its value and pack them across the card, instead of three columns stretched over the page.
- JSON backup schema version 8. Version 7 backups still restore; their coverage text is converted the same way.

### Fixed
- Text on the vehicle overview page can be selected and copied again; the click-to-edit cards no longer cover their own values (#179).
- Home page fuel economy no longer quotes a towing figure as if it were ordinary economy; it shows the non-towing average, with an "Including towing" figure beneath when a vehicle tows (#181).
- The home page remembers the vehicle sort order for the session (#180).
- Production images now install from `uv.lock`, so they no longer resolve a different dependency set on every build.
- Registered the four models missing from `app.models`, which left the ORM registry incomplete for anything importing it directly.

### Build
- Migration 107: household insurance policies (FATAL; back up first).
- Migration 108: standard insurance coverages (FATAL; back up first).
- Migration 109: saved reminder pack tables (additive).
- Backend dependencies bumped, including granian 2.8.3, starlette 1.6.0, sqlalchemy 2.0.54, numpy 2.5.3, ruff 0.16.8 and pyright 1.1.414.

## [3.5.0] - 2026-09-18

### Added
- Reminder snooze: hide a pending reminder from overdue/upcoming counts and notifications until a date; due dates stay unchanged.
- Octane and diesel grade (on-road/off-road) on fuel records, prefilled from the last fill-up (#164).
- WiCAN firmware notifications fire once per release, with a per-device "skip this version" in LiveLink settings.
- Recurring reminders: a maintenance rule (interval in distance, months or hours) per vehicle, from a pack, the reminder form or a service line item (#165).
- Completing a reminder takes the real date and reading and can log or link a service visit; the next reminder is created from it.
- Applying a reminder pack previews first: it counts from the most recent matching service and adopts an existing reminder instead of adding another.
- Canonical maintenance types on service line items and reminders; a "possible duplicate" flag and a reconcile action for reminders of one type.
- `GET /api/maintenance-types`, `/api/vehicles/{vin}/maintenance-rules` and the reminder `complete`, `apply-pack/preview`, `duplicates`, `reconcile` and `reconcile-duplicates` endpoints.

### Changed
- A reminder created from a service line item is anchored on that visit's date and odometer, not on the vehicle's latest reading.
- Mark done records today's date and the nearest reading and still advances a recurring reminder.
- Every pending reminder with a mileage or hours target reports `projected_usage_date` separately from its calendar threshold.
- Reminder packs declare `maintenance_type` and intervals (`interval_km`, `interval_months`, `interval_days`, `interval_hours`); the v3.4 keys still load.

### Fixed
- Editing a fuel, service or DEF date moved its auto-synced odometer reading instead of leaving a duplicate at the old date; existing duplicates are repaired at upgrade (#171).
- Restoring a JSON backup dropped each fuel record's fuel type and hauling flag.
- Server and browser now compute "today" in one household time zone (Settings -> System -> Timezone, then MYGARAGE_TIMEZONE, then the container zone); tire defaults used UTC and everything else used the container zone, so evening dates disagreed west of Greenwich.
- An incidental timezone=UTC settings row written by earlier System-tab saves is removed once at upgrade when the container zone differs; re-select UTC in Settings if you had deliberately chosen it.
- Backend log statements sanitize user-provided values (CodeQL log-injection).
- Importing with Skip duplicates dropped a second reading from the same day.
- Applying a pack no longer duplicates a reminder already tracking the same maintenance.
- Saving an overdue distance or hours reminder unchanged no longer fails validation or moves its target to the current reading.
- Correcting a service's maintenance type moves the old type's reminder off it, and the new type can count from it.
- Dismissing or deleting a recurring reminder stops it repeating instead of having it come back on the next service.
- Resolving duplicate reminders refuses a request mixing maintenance types.
- Deleting the service a reminder counted from re-anchors it on the previous matching service instead of keeping the deleted one.

### Security
- Frontend: drop all `overrides` (`bun audit` clean).

### Build
- Migrations 103-106: reminder `snoozed_until`, device firmware notification state, fuel `octane`/`diesel_grade`, odometer-sync duplicate repair.
- Migration 101: `vehicle_maintenance_rules`, `service_line_items.maintenance_type` and the reminder anchor, completion and rule columns.
- Bump Bun to 1.4.2.
- Pin Node 24 in `.nvmrc`.
- Bump shared-workflows to v1.6.0-rc1.
- Frontend: replace `@vitejs/plugin-react-swc` with `@vitejs/plugin-react`.
- Frontend: merge `vitest.config.ts` into `vite.config.ts`.
- Frontend: move Vite config off deprecated options.
- Frontend: switch ESLint config to `defineConfig`.
- Frontend: drop `baseUrl` from tsconfig.
- Frontend: exclude `src/__tests__/` helpers from coverage.

### Dev Dependencies
- **@playwright/test**: 1.61.1 → 1.63.0
- **@testing-library/dom**: added at 10.4.2
- **@testing-library/jest-dom**: 6.9.1 → 7.0.1
- **@testing-library/react**: 16.3.2 → 16.3.3
- **@testing-library/user-event**: 14.6.1 → 14.6.7
- **@types/leaflet**: 1.9.21 → 1.9.22
- **@types/node**: 26.1.1 → 24.13.5
- **@types/react**: 19.2.17 → 19.3.0
- **@types/react-dom**: 19.2.3 → 19.3.0
- **@typescript-eslint/eslint-plugin**: 8.64.0 → 8.70.0
- **@typescript-eslint/parser**: 8.64.0 → 8.70.0
- **@vitejs/plugin-react**: added at 6.1.1
- **@vitejs/plugin-react-swc**: 4.3.1 → removed
- **@vitest/coverage-v8**: 4.1.10 → 5.0.1
- **@vitest/ui**: 4.1.10 → 5.0.1
- **autoprefixer**: 10.5.4 → removed
- **eslint**: 10.7.0 → 10.10.0
- **eslint-plugin-react-refresh**: 0.5.3 → 0.5.7
- **globals**: 17.7.0 → 17.12.0
- **jsdom**: 29.1.1 → 30.0.1
- **typescript-eslint**: 8.64.0 → 8.70.0
- **vite**: 8.1.5 → 8.3.0
- **vitest**: 4.1.10 → 5.0.1

### App Dependencies
- **@hookform/resolvers**: 5.4.0 → 5.9.1
- **@schedule-x/calendar**: 4.6.1 → 4.8.0
- **@schedule-x/calendar-controls**: 4.6.1 → 4.8.0
- **@schedule-x/events-service**: 4.6.1 → 4.8.0
- **@schedule-x/theme-default**: 4.6.1 → 4.8.0
- **@tanstack/react-query**: 5.101.2 → 5.103.1
- **@tanstack/react-query-devtools**: 5.101.2 → 5.103.1
- **axios**: 1.18.1 → 1.20.0
- **i18next**: 26.3.6 → 26.4.2
- **i18next-http-backend**: 4.0.0 → 4.0.2
- **lucide-react**: 1.25.0 → 1.46.0
- **react**: 19.2.7 → 19.3.0
- **react-dom**: 19.2.7 → 19.3.0
- **react-hook-form**: 7.82.0 → 7.88.0
- **react-i18next**: 17.0.10 → 17.0.14
- **react-is**: 19.2.7 → 19.3.0
- **react-router-dom**: 7.18.1 → 7.18.4
- **recharts**: 3.9.2 → 3.10.1
- **sonner**: 2.0.7 → 2.0.8
- **temporal-polyfill**: 1.0.1 → 1.0.5
- **zod**: 4.4.3 → 4.6.5

## [3.4.0] - 2026-09-15

### Upgrade note

Back up first. Migration 100 adds a nullable column to `tires`.

### Added

- Mount date and odometer on the Add Tire form, with the nearest odometer reading suggested (#153).
- A date on every tire operation, so a swap can be logged after the fact.
- Mount history on every tire, with editing of each period's dates, odometers and notes.
- Add a past mount period from a tire's history.
- Contradictions in a tire's mount history are badged, with a Fix button on the card.
- Tire cards show the mount date and odometer, or the date a tire went into storage.
- A storage location on a tire (#153).
- Retired tires can be shown on the Tires tab and restored to storage.
- A tread reading can be deleted from a tire's history.

### Changed

- A vehicle's current odometer is the highest reading of its latest day.

### Fixed

- The Add Tire form never sent the mount odometer, leaving the tire's distance and wear estimate blank.
- Tire operations accepted a history that contradicts itself, such as a dismount before its mount.
- A retired tire could be mounted or rotated through the API.
- Two simultaneous mounts at one corner returned 500 instead of 409.
- The Log Reading date defaulted to the UTC date instead of your local date.
- Imperial conversions in the app and server now use the same exact factors.
- Tire operations could overwrite a same-day odometer reading from a service visit, fuel-up or LiveLink.
- Re-saving a fuel, DEF or service record could overwrite a same-day tire odometer reading.
- LiveLink skipped its odometer reading on a day that already had one from another record.
- SD-card backfill could stop importing a device's logs when a reading appeared twice in one file.
- A LiveLink reading replayed after a drive ended was left out of that drive's totals.
- A re-run SD-card backfill did not extend two drives that touch end to start.
- Fuel, DEF, hours and vehicle JSON imports ignored skip duplicates for rows repeated within one file.
- One invalid row could discard a whole JSON import.
- An import that failed partway could leave some of its rows saved.
- CSV imports longer than about ten rows were refused with "Could not determine delimiter" (#163).

## [3.3.1] - 2026-09-10

### Behaviour note

Wear estimates change with this release, some sharply downward. The distance
they are computed over no longer includes kilometres driven on another set,
so a projection that read 12,000 km of remaining life on a seasonal set may
now read 4,000. Nothing about your tires changed; the earlier figure was
wrong, and wrong in the direction that says a worn tire is fine.

Two related changes: an estimate that was blank on a tire carried through
migration 097 can start appearing once a recorded dismount bounds its assumed
mount period, and a tire measured below its minimum now says to replace it
even when its mount history is incomplete, where the card previously asked
for an odometer instead.

No backup is needed. This release changes no data and adds no migration.

### Fixed

- Tire wear is projected over the distance driven on that tire between its two tread readings, not the vehicle's odometer span between them, which counted distance driven on the other seasonal set and over-stated remaining life (#153).
- A tire measured at or below its minimum tread says to replace it whatever its mount history, instead of asking for a mount odometer while the low-tread reminder was already raised.
- A low-tread reminder belongs to its tire rather than to its title, so one a user wrote with the same name is no longer adopted or completed by the app.
- A tire in storage no longer produces a reminder titled "Tire tread low (None)", and two stored tires no longer collide on that one title.
- Low-tread reminders can be edited. A pending row left uneditable by an older version (a combined date-and-mileage type with no mileage, which every edit rejected) is repaired to a plain date reminder the next time its tire syncs; a reminder you've since given a real mileage target is left untouched.
- A reversed mount period is no longer skipped as unrelated before it is checked for being reversed, which could let it through silently while a second period still published a wear projection over the corrupt history.
- A tire's tread scalar set below its minimum with no matching reading no longer dates the replace-now result from an older, healthy reading; the date is withheld instead of misattributed.

## [3.3.0] - 2026-09-04

### Upgrade note

**Back up first, and read this in full.** This release cannot be downgraded.

#### Before upgrading

Take a full backup: `POST /api/backup/create-full`, or Settings -> Backup ->
Create Full Backup. On SQLite this uses the SQLite Online Backup API; MyGarage
runs in WAL mode, so a plain `cp` of the database file produces a copy that is
torn but plausible. On PostgreSQL, use `pg_dump`.

The backup is the only way back. There are no down-migrations, and once this
release's migrations have run, an older image cannot read the database.

#### Odometer units on custom PIDs

If any LiveLink device reports a custom odometer PID (a bare `ODOMETER` autopid
rather than the standard `A6-ODOMETER`), its stored odometer telemetry and
drive-session odometers are in miles and this release starts reading them as
kilometres. Migration 096 classifies the devices but deliberately converts no
data: an instance that has already converted by hand cannot be told apart from
one that has not, and converting twice is unrecoverable.

The repair tools must see the data exactly as the migration left it, before any
new reading arrives. Start the container in maintenance mode to get that window:
migrations run, but no telemetry can be written by any path: the scheduler and
MQTT subscriber do not start and cannot be restarted, the two ingest endpoints
and the admin SD-card backfill answer 503, and the three telemetry writers
themselves refuse. So neither a dongle replaying its buffer, nor a manual
backfill, nor an MQTT restart can land readings mid-repair. The rest of the
admin API stays open, so you can watch the repair and turn maintenance mode back
off.

```
# 1. start in maintenance mode (compose: add to the service's environment)
MYGARAGE_MAINTENANCE_MODE=1

# 2. run the repair, in this order
docker exec -w /app mygarage python tools/backfill_livelink_odometer.py --apply
docker exec -w /app mygarage python tools/normalize_telemetry_odometer_units.py --apply
docker exec -w /app mygarage python tools/fix_session_odometer_units.py --apply
docker exec -w /app mygarage python tools/recompute_session_aggregates.py --apply

# 3. remove MYGARAGE_MAINTENANCE_MODE and restart
```

The tools default to the instance's own configured database, so `--db` is only
needed to point one somewhere else; it accepts a path or a full SQLAlchemy URL.
Both SQLite and PostgreSQL are supported, and the sequence is exercised
end-to-end against both in CI.

The order matters. The odometer backfill reads telemetry as the device reported
it and applies the device's declared unit, so it has to run while the history is
still device-native; after the conversion it would multiply an already-metric
figure again, and an inflated odometer record becomes the floor every later
reading must beat rather than something a later reading corrects.

Each tool is dry run by default and reads from the data whether its work is
still outstanding, so running one twice cannot double a value. Where that cannot
be decided safely, the tool says so and **exits 2** rather than guess: the
reconstruction refuses telemetry that already reads as metric, and the two
converters refuse a device whose history mixes miles and kilometres, which is
what a run started after new readings landed leaves behind. A dry run that
refused something also exits 2, so a script may gate `--apply` on it.

**`recompute_session_aggregates.py` will lower the distance on old drives, often
sharply.** A session's distance used to be the difference between the vehicle's
newest odometer reading when it closed and when it opened, so every kilometre
driven while no session was open was charged to whichever session opened next.
That tool recomputes each session from the telemetry inside its own window, and
a session that was mostly a parked vehicle checking in contains very little. On
the instance this was developed against, one vehicle's recorded session distance
went from 3,890 km to 340 km.

Of that 340 km, 104 km was recomputed from telemetry still on disk and 236 km is
older figures left untouched on 18 sessions whose telemetry has since been
pruned. Nothing blanks a session it cannot recompute, because for a drive past
the retention horizon that stored figure is the only record left of it. So the
total after this step is a mix of the two, and it keeps shrinking as more
history ages out.

Your vehicle's mileage is not affected. Odometer records are a separate table
fed by its own readings, and nothing here writes to it. Only the distance shown
against individual LiveLink drives changes.

**How far back the repair reaches.** All four tools work from telemetry still on
disk, and telemetry is pruned to `livelink_telemetry_retention_days` (default
90). Readings older than that are gone and cannot be reconstructed. If you want
more history repaired, raise that setting and wait for the data to age out more
slowly *before* upgrading; the nightly prune runs at 04:00.

#### Drives are counted differently from this release on

A drive session used to start whenever the dongle could reach the broker. A
parked WiCAN checks in roughly every 95 minutes, so most recorded "drives" were
a parked vehicle: on the instance this was found on, 2,975 of 3,238. Drives
taken out of broker range were missed instead.

Sessions are now decided by movement, so from this release your drive count
drops sharply and the remaining drives are real ones.

Existing history is left exactly as it was: nothing is deleted, merged or
rewritten. Every session records which rule produced it, so drives recorded
before this release stay marked as such and a later release can revisit them.
Old drives keep their boundaries even if you run the repair sequence above,
which only recomputes the figures inside a window it does not move.

The drive list does hide the sessions in which nothing moved, which is most of
them, and names the count so the page never just looks empty. A real journey
recorded by the old rule still shows, tagged so its figures can be read with
the right expectations.

If your device reports no speed or odometer that MyGarage recognises, it will
record no drives at all. LiveLink settings names the device, and the container
log lists the readings it does send; set **How drives are detected** to "By
device connection" to keep the old behaviour for it.

#### Tire wear estimates go quiet until you record a mount odometer

Migration 097 gives every existing tire an assumed mount period whose starting
odometer is unknown, because nothing recorded one before now. Until you supply
it, the tire card says which reading is missing instead of showing a figure.

If you have only ever run one set, the old estimate was correct for you and you
lose it until you enter that number. It is withheld rather than relabelled
because for anyone running a second set it was wrong by the distance driven on
the other set, and wrong in the direction that says a worn tire is fine. One
odometer per tire, on its mount, restores the estimate.

### Added
- Structured vehicle maintenance specs (oil viscosity/capacity/filter, lug-nut torque, coolant/brake/transmission fluid) with an Overview editor (migration 095).
- Opt-in **Ask My Garage** assistant: grounded Q&A over specs, service history, and LiveLink DTCs. See [docs/tier2-features.md](docs/tier2-features.md).
- LiveLink devices carry an odometer unit, inferred from the PID shape and editable per device in LiveLink settings (migration 096). A standard `A6-ODOMETER` PID is kilometres per SAE J1979; a custom autopid is whatever the dash shows, and the instance can now say so.
- `backend/tools/backfill_livelink_odometer.py` reconstructs the odometer records the units regression below discarded, from raw telemetry already on disk. Dry run by default, and it never overwrites a day that already has a record.
- German translation updated across all six namespaces; thanks [@SCDT95](https://github.com/SCDT95) (#155).
- Tires record mount periods, so a tire's distance is summed over the times it was actually on the vehicle rather than taken from the odometer (migration 097, #153).
- Retire a tire instead of deleting it. Retiring keeps every reading and mount period; delete is still there for a tire entered by mistake (#153).
- Rotate all four tires in one action, choosing from the four standard patterns (#153).
- Tire sets: name a group such as "Winter studded" and fit it in one action, each tire returning to the corner it was last on (#153).
- Tires can be entered straight into storage, so a set you own but have not fitted is tracked like any other (#153).
- The tire card shows distance on tire, and says which reading is missing when it cannot work one out (#153).
- The drive list hides sessions in which the vehicle never moved, and says how many it is holding back. The old rule opened a drive whenever the device connected, so a parked vehicle checking in became one: on the instance this was developed against that is 2,921 of 3,262 recorded sessions. Nothing is deleted and one click shows them. The filter is movement, not the rule that recorded the session, because 341 of those same older sessions are real journeys.
- Vehicles record a fuel filter part number alongside the oil filter (migration 099). Available to every vehicle rather than diesels only: a diesel's filters are a scheduled item, and an older petrol vehicle's inline filter is a real service part too. A vehicle without one leaves it blank and the card omits the row.
- Engine oil capacity is read in quarts wherever fuel is read in gallons. It shared the fuel unit, so a reader on US gallons was asked for gallons of engine oil: entering `12` for a 12-quart engine stored 45.4 litres and the card read `12 gal` straight back, which made the error invisible from the screen. A reader on litres is unaffected, and a UK reader gets the Imperial quart.
- Drive distance is read from the finest distance signal a device publishes, not from the odometer alone. A WiCAN reporting its odometer only every 24 km recorded no distance for any trip shorter than that, which was most of them; the standard `31-DISTANCESINCECODECLEAR` PID alongside it resolves to 1 km. A device whose odometer already resolves at least as finely is unchanged, and a distance counter never supplies a session's odometer readings.
- Two LiveLink settings: **Stop before a new drive** (default 15 minutes) sets how long a stop lasts before the next movement counts as a separate drive, and **How drives are detected** switches between movement and the old connection-based rule.
- Analytics has a Tires section: tread over time, projected life, distance on tire, and a readiness block naming the one reading to record next (#152). It is on the Analytics page only for now; the PDF report and the garage export do not include it.

### Changed
- Drive sessions are detected by movement rather than by the dongle connecting. A parked vehicle checking in no longer records a drive; see the upgrade note.
- **BREAKING (API):** `POST /api/vehicles/{vin}/tires` no longer accepts `position` and creates a stored tire. Mount it afterwards, or use `POST /api/vehicles/{vin}/tires/create-and-mount`, which does both atomically. A payload carrying `position` is rejected with HTTP 422 naming the field.
- Settings -> Integrations is laid out on the same cards as the rest of the app. It was still on pre-v3.0.0 markup, so seven sections hand-rolled their own headers, and a fixed two-column grid paired the tall NHTSA card against two short ones and left a quarter of that row empty. The sections now flow, and each one's description and toggle text sit in the same place.
- Integrations follows the Title Case rule: names of things are Title Case (LLM Features, Telegram Fuel Bot, Webhook Ingest Token, API Base URL) and toggle labels say what they do in sentence case. Both spellings were previously on the same screen.

### Fixed
- Drives taken out of range of the broker are recorded. Readings pulled from the dongle's SD card could update an existing session but never create one, so a drive away from home was recorded as nothing at all.
- A stop no longer splits one drive in two. The five-minute setting detects a lost connection and was also being used to end drives, so any stop longer than that became two trips: a charge, a fuel stop, or a school pickup.
- A drive ends when the vehicle stops moving, not when the dongle stops talking. Sessions were being closed at the last check-in, padding every drive with up to 95 minutes of parked readings and dragging its average speed down.
- Ending a drive no longer marks the ECU offline, which had been blocking remote commands after every trip.
- A drive session is closed when the ECU reports offline. The check looked for a change of state that had already been recorded, so it never fired and the session was left to time out instead.
- Two ingest paths arriving at once can no longer create a second, orphaned drive session that nothing ever closes.
- Warranty, insurance and tax CSV work in both directions. Export returned HTTP 500 for any vehicle with a warranty or an insurance record, and import rejected every warranty, insurance and tax row with "Invalid record data", blaming your file for an application bug. No tax record had ever imported successfully.
- Warranty CSV exports the mileage limit, in your own units. The column was missing entirely.
- Reminder notifications work on PostgreSQL. The notification timestamp was written with a timezone into a column that has none, so the write failed and no reminder notification had ever been sent on a PostgreSQL instance. SQLite accepted it, which is why it went unnoticed.
- Saving a service visit no longer does nothing without saying why. A value the browser rejected, such as a negative cost, a third decimal place or a blank date, aborted the save with no message, and where the field was inside a collapsed line item there was nothing on screen to look at.
- The tire wear estimate no longer over-states remaining life for anyone running two sets. It measured the whole odometer span between two readings, which counts the distance driven on the other set (#153).
- The odometer you type into a mount, dismount, rotation, retirement or tread reading is recorded as an odometer reading, so a tire's distance completes without entering the same number twice.
- The maintenance tools are now in the runtime image. `backend/tools/` was built and then discarded, so every command in the upgrade note above failed with `can't open file`.
- The maintenance tools work on PostgreSQL. Three of them hardcoded a SQLite path, which on PostgreSQL created an empty SQLite file and then failed with `no such table`, leaving those instances with no repair path.
- `MYGARAGE_MAINTENANCE_MODE=1` starts the instance for migrations only: no scheduler, no MQTT subscriber, and telemetry ingest answers 503. The upgrade note asks operators to repair data before new readings land, and there was previously no window in which that was possible.
- A dry run of `normalize_telemetry_odometer_units.py` that refused a mixed-unit device now exits 2 like its sibling tool, instead of reporting success.
- Drive-session speed, RPM and temperature figures now count readings that arrive after the session has closed. A WiCAN buffers readings while it cannot reach the broker and replays them later with their original timestamps, and a session was summarised once on close, so a drive that peaked at 85 km/h could be recorded as 20. `backend/tools/recompute_session_aggregates.py` repairs sessions summarised before the fix.
- Drive-session distance measures odometer movement inside the session. It was the difference between the vehicle's newest reading at each end, whatever their age, so every kilometre driven while no session was open was charged to whichever session opened next: a vehicle idling in a driveway for eleven minutes at a top speed of 2 km/h was credited with 14 km. Sessions that recorded distance the vehicle did not cover in that window are repaired by the same tool.
- Readings pulled from a dongle's SD card now update the drive sessions they fall inside, and their odometer values are converted to kilometres. That path bypasses live ingest by design, because a pull is tens of thousands of rows, so it had been bypassing both. It is the only path for anything driven out of range of the broker.
- SD-card backfill logs why it failed. It reported a count of errors and discarded the messages, so a device that had been failing for weeks gave nothing to diagnose from.
- A device that has published both a standard `A6-ODOMETER` and a custom odometer key is left unclassified rather than called metric. One device-wide unit cannot describe two series, and the stored value overrides the per-key inference, so the custom key's miles were being kept as kilometres and a single drive could report tens of thousands of kilometres.
- Changing a device's odometer unit after it has recorded readings is refused, with the conversion named. It only changed how later readings were read, leaving the stored ones in the other unit; because the highest odometer record is kept as a floor, an inflated one is not corrected by later readings but silences them.
- LiveLink odometer auto-recording, silently dead since v2.26.2 for any device reporting a custom odometer PID. The reading was taken as kilometres whatever the device sent, so a dongle reporting miles produced a value below the vehicle's real odometer and the "must be a new higher reading" guard discarded every one of them without logging. That guard now logs when it drops a reading.
- Drive sessions on a vehicle whose dongle reports the standard `A6-ODOMETER` PID recorded no odometer and no distance at all. The lookup matched parameter keys exactly against a list that omitted the standard PID.
- Drive-session odometer readings from a custom PID are converted before they are stored, so a session's distance is no longer understated by the miles-to-kilometres factor. `backend/tools/fix_session_odometer_units.py` converts sessions recorded before the fix; it is dry run by default and reads whether the work is still needed from the data, so running it twice cannot double a value.
- Odometer telemetry is stored in canonical kilometres like every other unit-bearing value, instead of being kept in whatever unit the device happened to send. `backend/tools/normalize_telemetry_odometer_units.py` converts readings stored before the fix; it is dry run by default and reads whether the work is still needed from the data, so running it twice cannot double a value.
- The Live, Sessions and Trips tabs label distance and odometer readings in your own units instead of showing them as `(unknown unit)`. That marker was correct while a custom odometer PID's unit was genuinely unknowable, and it is retired now that devices declare their odometer unit and the backend normalises on ingest.
- Intake manifold absolute pressure is shown as a pressure again, not a temperature. Its name contains "intake", which the display layer matched as a temperature before it ever looked at the kPa the device declares. A declared unit now takes precedence over any guess made from the parameter's name.
- LiveLink live gauges no longer render parameters a vehicle stopped reporting long ago. The latest-value table is never pruned, so a misattributed first ingest left one vehicle showing another vehicle's cards indefinitely. Staleness is judged against the vehicle's own most recent reading, so a parked vehicle keeps its full dashboard.

## [3.2.0] - 2026-08-30

### Added
- Settings → System has a Custom unit system, with its own control for distance, speed, length, volume, fuel economy, pressure, temperature, mass, torque, tire tread depth and the gallon your MPG is measured in, so an account can read litres with miles and tire pressure in PSI (migration 093, #152, #153). The gallon control is offered whatever your volume unit is, because MPG names a gallon even when you fill up in litres.
- The unit controls write to your account when you have one, and to this browser when you do not, so a signed-out visitor and an instance with authentication disabled can hold a full custom set rather than only Imperial or Metric.
- Instance-wide default unit set for anonymous clients and new accounts.
- CSV import reads schema v6 per-column unit headers (`Odometer (mi)`, `Volume (gal_uk)`, `Price Per Unit (gal_us)`), taking each column's unit from the file rather than from any account preference (#152).
- CSV export writes schema v6 per-column unit headers in the reader's own units, so a file exported by a user with custom units round-trips back to the same values (#152). One CSV is not covered: the LiveLink session export still writes `distance_km` and raw km/h speeds for everyone.
- All-records report CSV gains a `Volume (<unit>)` column, so a fill-up's quantity is a number a spreadsheet can sum (#152).
- Settings → System has a control for the instance-wide default unit set. It applies to signed-out visitors, to every client when authentication is disabled, and to each new account at creation. Admins see it, and so does the single user on an instance with authentication disabled.
- The unit settings are translated into German, French, Polish, Brazilian Portuguese, Russian and Ukrainian (47 strings each). Unit symbols stay as they are in every language; only the names around them are translated. Machine-drafted and not yet read by a speaker, so corrections are welcome.
- Tire readings accept a pressure on its own. Tread depth was required while the odometer was optional, so anyone tracking a slow leak without a tread gauge could not log a reading at all (#152). A reading still needs at least one of tread or pressure, and one that carries no tread now leaves the tire's recorded tread alone instead of erasing it.
- Clicking a tire card shows its logged readings: tread, pressure and odometer for every reading, in your own units (#152). They were recorded and sent to the browser already, and nothing displayed them.

### Changed
- **BREAKING (API):** `unit_preference` is no longer accepted by `PUT /auth/me` or `PUT /auth/users/{id}`. A self-update carrying it is rejected with HTTP 422 and an admin update carrying it is ignored; units are written through `PUT /auth/me/units`, which sets or clears all eleven per-quantity units in one request, so a script or integration that set units through a profile update needs changing.
- Instances set to UK gallons store their imperial users as a custom unit set. The migration itself changed no displayed value; the unit changes listed below are separate.
- Tire tread now displays and is entered in the unit you use: thirty-seconds of an inch for imperial accounts, millimetres for metric. It was millimetres for everyone, and no conversion existed.
- Metric tire pressure now reads in kPa on the tire card, matching the form beside it, which already used kPa.
- The odometer field on the fuel and DEF forms now reads and is entered in whole miles or kilometres. No stored reading moves: opening a record and saving it without touching that field posts the value back exactly as it was stored.
- UK-gallon accounts will see existing fuel prices read back about 20% higher than before: a price entered as 6.000/gal now reads 7.206/gal. Only accounts on instances set to UK gallons are affected. If a record was entered while this instance was already set to UK gallons, its stored price is about 20% too high and re-entering the price you actually paid corrects it. If it was entered while the instance used US gallons, the stored price is right and the new reading is right; leave it alone.
- The tire wear projection reads in whole units. Metric readers see no change.
- Engine RPM now reads `3,200` everywhere, instead of `3200` on the widget and `3,200` on the session tile.
- LiveLink session distance is shown as a plain number marked `(unknown unit)`. The device reports it without saying whether it is miles or kilometres, so the previous label was a guess. Nothing about the stored data changed.
- Fuel and DEF CSV column headers change spelling for everyone, metric readers included: `Liters` is now `Volume (L)`, `Price Per Liter` is `Price Per Unit (L)`, `Outside Temp (C)` is `Outside Temp (c)`, `OBC L/100km` is `OBC Economy (l_100km)`, and `OBC Avg Speed (km/h)` is `OBC Avg Speed (kmh)`. A spreadsheet or script that reads these files by column name needs updating. Every older file still imports unchanged.
- Exporting with `?units=imperial` now writes US gallons and marks the file `imperial`, even on an instance set to the UK gallon standard. Files already marked `imperial_uk` still import correctly and always will.
- CSV import now refuses an ambiguous or self-contradictory file with HTTP 400 naming the cause, instead of guessing: an unknown unit token, a unit token for the wrong quantity, an unrecognised `unit_system` marker, two columns for the same quantity, and rows that disagree about `unit_system` or `units_version`.
- Service-history and all-records report CSVs are now written in the reader's own units, with the unit named in the column header (`Odometer (mi)`, `Volume (gal_us)`). Both were kilometres and litres for everyone.
- The service-history report CSV's `Mileage` column is now `Odometer (<unit>)`, matching every other CSV the app writes. `Mileage` is still read on import from older backup files.
- All-records report CSV fuel rows describe the fuel grade instead of repeating the quantity as text (`40.000L`); the quantity moved to the new `Volume` column.
- Importing a report CSV is refused with HTTP 400, whatever version exported it. A report is a printable summary, not a backup: importing an all-records report created a service visit out of every fuel fill-up, recorded as Maintenance and indistinguishable from real service. Backups from Export still import, v2-era files included.
- Report CSVs write a value of exactly 0 as a number instead of leaving the cell blank: 0 km is a real reading on a new vehicle, and a warranty repair really can cost $0.00. A blank cell now means only that nothing was recorded.
- A standalone odometer CSV whose only distance column is a bare `Reading`, with no units marker and no schema version, is now read as miles (the v2 export shape) rather than kilometres.
- PDFs and notifications now follow each user's unit preferences. Two surfaces do not: low-tread reminder notes still use millimetres and kilometres, and LiveLink threshold alerts still report the unit the device sent.
- The Vehicle Analytics PDF's "Cost Per km" card is now "Cost Per Distance", and its value states its own unit (for example, $42.00/100 km).
- Vehicle Analytics PDF fuel economy now shows two decimal places for metric readers instead of one.
- Reminder notifications now show due-mileage and due-hours with consistent decimal precision instead of echoing the stored value's raw decimals.
- Widget `odometer` (v1 and v2) rounds the mile figure once instead of twice, which moves about one reading in 200 by a single mile. The field is still miles for every user.
- The standalone US/UK gallon control in Settings → System is gone. The instance-wide default unit set replaces it, and an account picks its own gallon under Custom units.
- The `imperial_gallon_standard` setting row is kept, deliberately, as the seed and fallback the default unit set is rebuilt from if its own row is ever deleted. Nothing in the browser reads it any more.
- Distances read to whole miles for imperial accounts everywhere the web app shows one, so an odometer that read `99,419.27 mi` now reads `99,419 mi`. It matches the entry fields, which already took whole miles. Stored values do not move, and neither does the metric reading itself; a metric account that shows both units reads its parenthesised mile figure in whole miles too.
- Metric accounts read whole kilometres in the odometer field on the odometer and service-visit forms, so a stored `72420.5` reads `72421`. Only the reading changed: saving without touching the field posts `72420.5` back.
- Metric fuel economy reads to two decimals, so `7.2` now reads `7.20 L/100km`, and a fuel economy of exactly zero reads `0.00 L/100km` instead of `N/A`. MPG is unchanged at one decimal, and both MPG and km/L still read `N/A` at zero, because a reciprocal unit has no finite value there.
- Metric volume entry fields show two decimals, so a stored `45.461` litres reads `45.46`, matching every other volume in the app. The price field beside it keeps three decimals, because a price is a rate over a volume rather than a volume; the third decimal of the stored volume is posted back unchanged if you do not edit the field.
- The engine-hours fuel rate is labelled `gal/hr` instead of `GPH`, which never said which gallon it meant, and a rate of zero now reads `0.00 L/hr` instead of `N/A`. No fuel burned over an hour is a real reading, not a missing one.
- The propane tank-size field is labelled `lb` rather than `lbs`.
- The DEF and propane consumption caption names both of your units, so an account using litres with miles reads `L/1,000 mi`, and the cost-per-distance caption reads `Cost/1,000 mi` rather than `Cost/1k Miles`. Both denominators are grouped for your language, so a German reader gets `L/1.000 km`.
- The mileage examples in the reminder and service line-item forms are one figure for every account (`e.g., 100000`) instead of a preset imperial or metric one, and the fuel and propane volume and price examples name your own gallon. A UK-gallon account was shown a US-gallon example, for a unit 20% larger.
- The receipt-parse preview shows the volume in your own unit (`12.50 gal`) instead of the canonical litres it always printed (`47.318 L`), so it agrees with the field that accepting it fills in.
- Choosing Imperial or Metric clears the per-quantity units you have set and applies the preset everywhere, after a confirmation that says so before anything is saved. On an instance set to UK gallons, where the migration stored each imperial account as a custom set, this is what makes those two buttons change what you read.
- An account whose gallon is the UK one lands on the US gallon when it chooses Imperial, because there is one imperial preset and it is US. The confirmation names it before you commit; to keep the UK gallon, choose Custom and set the gallon there.
- The Analytics CSV export's cost-per-distance row label follows the same change as the card: it was a hardcoded English `Cost/1k Miles` or `Cost/100 km` and now reads in your language, named for your distance unit. It is a summary export rather than a backup, so nothing that re-imports is affected.
- Translation coverage regressed on purpose in six languages: 8 strings in German, 12 in French and 3 each in Polish, Brazilian Portuguese, Russian and Ukrainian now fall back to English. Each was a translation of a sentence whose meaning changed with this unit work, mostly by naming a unit the reader does not use, and a confidently wrong translation is worse than an English fallback. They are up for retranslation.

### Fixed

- Clearing a tire's tread depth no longer marks a pending "Tire tread low" reminder as done. The check read a missing tread as a healthy one, so blanking the field in the tire editor dismissed a live warning that the tire was worn out. An unknown tread now leaves the reminder pending, and only a measured tread above the threshold completes it.
- A default unit set written through the settings API is refused with HTTP 422 unless it is a complete, in-vocabulary set. It used to be accepted, and an unreadable value silently reverted every signed-out client to US imperial with nothing in the response to say so.
- Screens, forms and lists take each quantity from its own unit, instead of from one imperial-or-metric flag collapsed out of your volume choice. An account that used litres with miles read kilometre distances, cost per 100 km, and DEF and propane consumption per 1,000 km, on the same cards whose odometer column was in miles.
- UK-gallon accounts stored fuel, DEF and propane prices about 20% too high, and read them back with the same wrong factor so the form looked correct. Volume and price now use your own gallon (#152).
- Anonymous visitors were shown imperial units regardless of the instance default, because the fallback was hardcoded rather than read from the configured default.
- Fuel economy for UK-gallon accounts was calculated with US gallons, so MPG read about 20% low beside a correctly converted volume.
- A metric account entering a volume with three decimals, such as `47.3176` litres, could not save the record at all.
- The shop and POI map drew its search-radius circle at imperial scale for everyone, whatever the account's units.
- DEF tank capacity entered in gallons was stored using the US gallon on instances set to UK gallons.
- Logged-out visitors who have never picked a unit system now see the units the instance is configured for, instead of always imperial. A visitor who has picked one keeps that choice.
- A browser upgrading from the older unit settings no longer freezes a gallon flavour it never chose, and neither does toggling show-both units afterwards. It was reachable on a UK-gallon instance whose first settings fetch after the upgrade failed, and on any instance whose admin later switched the flavour, and it left every volume and fuel economy about 20% wrong with nothing that could correct it afterwards.
- PSI-to-canonical conversion returned bar instead of kPa.
- Exporting an imperial CSV backup and importing it again silently changed the data. Miles and gallons were written with two decimals, so 500.00 km came back as 500.01 and 40.000 L came back as 40.012, drifting further on every round trip. v6 writes enough decimals to be exact.
- Fuel CSV import reads back the outside temperature, on-board economy and average speed columns the exporter has always written; they were silently dropped, so those three values were lost on every export-and-reimport.
- Service-history and sale-history report odometer values now round consistently instead of disagreeing between the two reports.
- Long values in PDF report KPI cards shrink to fit instead of splitting mid-number; the longest, such as a cost per distance shown in both units, still wrap onto a second line at the smallest readable size.
- Odometer-milestone notifications no longer report kilometres as miles.
- A distance typed into a reminder or a service line item was stored as kilometres whenever your volume and distance units disagreed, so `500` miles until due was stored as 500 km and the reminder came due 189 miles early. It is stored as 804.67 km now. Reminders saved before this keep the value they were saved with, so re-enter the interval on any that come due too soon.
- The on-board-computer economy and average speed fields on the fuel form were labelled `L/100km` and `km/h` for every account and stored what you typed unchanged. Both now read, are entered in, and convert from your own consumption and speed units, and the suggestion preview beside them follows. A reading you copied off an imperial trip computer was stored as though it were metric, so re-enter any that look wrong.
- Opening a fuel, DEF or propane record and saving it without editing the volume or the price no longer rewrites either one. Both were converted to your unit for display and converted straight back on save, so a value that did not land exactly on the entry grid moved every time: across 27 measured value and unit-set combinations, 13 volumes and 16 prices moved, from 6 millilitres on a 10,000 litre fill (0.00006%) to the whole value at the smallest volume the API stores. The DEF tank capacity in Vehicle Settings had the same shift.
- The reminder mileage field read `Miles Until Due (km)` to a kilometre account, and `Quilômetros até o vencimento (mi)` to a Brazilian account using miles. It reads `Distance Until Due` now, and the unit comes from the field beside it.
- Fuel and DEF summary captions were hardcoded English in every language: a German fuel row read `Kosten/100 km` beside `Avg Cost/gal` and `45,5 L total`. The average-cost, total-volume and cost-per-distance captions are translated now, and `Total Liters` and `Total Gallons` are one caption that names your unit.
- The Analytics help modal and the fuel form's tip named MPG whatever units you use. Both name your own fuel-economy unit now, `Cost Per Mile` is `Cost Per Distance`, and the electric tip no longer promises a `kWh/100mi` figure the app does not calculate.
- The Settings units summary read `Using metric units: liters, kilometers, L/100km, °C, bar, kg, Nm` to an account using litres with miles and PSI. It lists the units you actually resolve to now, and the show-both example demonstrates your own pair instead of a fixed `25 MPG (9.4 L/100km)`.
- The notification settings read `miles before` to a kilometre account, and the odometer-milestone description promised milestones `(e.g., 100k miles)` where the check actually runs on 10,000 km boundaries. The lead field names your unit now, and the description no longer names a figure.

## [3.1.0] - 2026-08-24

### Added
- Tires: per-position tread / DOT / pressure tracking with wear projection and automatic low-tread reminders (migration 085).
- EV / PHEV charge sessions: SOC start/end, charge level (L1/L2/DCFC), home/public location, and battery SOH on fuel records (migration 086).
- Importers: Fuelio, Drivvo, and Tesla/ABRP charge CSV adapters (`/api/import/vehicles/{vin}/fuel/{fuelio,drivvo,tesla,external}`).
- Inbound webhooks: `POST /api/v1/webhooks/fuel|odometer|reminders/complete|telegram` authenticated with `webhook_ingest_token` (migration 087). Structured Telegram fuel commands (no OCR): `fuel <vin|nickname> <odo>[km|mi] <vol>[L|gal|kWh] [price] [cost]`.
- Vehicle types: Boat, UTV, Snowmobile, Bicycle, and E-Bike (Bicycle hides the fuel log; others remain motorized / hours-friendly where relevant).
- Tow pairing UI for trailer details (`tow_vehicle_vin`) plus linked-trailers list on tow vehicles.
- Built-in OEM/DIY reminder packs with apply-from-UI and `/api/reminder-packs` APIs.
- Matrix notification channel (homeserver + access token + room).
- Quick Entry / PWA deep links: `/quick-entry?action=add-fuel|add-service|odometer`.
- Opt-in LLM fuel receipt parse (Ollama/OpenAI-compatible; draft only). See [docs/tier2-features.md](docs/tier2-features.md).
- Dashboard **Family & Friends** garage lane: shared household vehicles always get their own section; lightweight reference vehicles (`external_vehicles` API) are opt-in via Settings → System (`family_friends_enabled`, default off). Optional VIN with NHTSA decode on add/edit autofills year/make/model. Contact name and phone are supported for reference vehicles. (migration 088).
- Settings → Integrations: inbound webhook token, Telegram fuel-bot enable, and LLM receipt-parse configuration.
- Fuel form: opt-in LLM receipt draft (text or image/PDF) with accept-into-form flow.
- Fuel list: Fuelio / Drivvo / Tesla-ABRP / auto-detect CSV import formats alongside MyGarage CSV.
- Vehicle analytics: configurable Spending Anomalies time range (3m/6m/12m/YTD/all/custom) — #130.
- Reminder packs: type-filtered catalog plus ATV/UTV and snowmobile packs; boats only see winterization.
- Quick Entry: engine-hours action + PWA shortcut (`?action=hours`); hours-default vehicle types on create/edit.
- Global search (vehicles + reminders) and in-app notification inbox (overdue/upcoming reminders).
- Supply barcode/QR scan on supply create/edit forms (migration 090).
- LiveLink session insights: idle time, harsh accel/brake counts from telemetry (migration 090).
- Sanitized for-sale history PDF (`/api/vehicles/{vin}/reports/sale-history-pdf`) plus export-before-delete in Archived Vehicles.
- DTC Phase 2 enrichment: common causes, symptoms, and fix guidance on LiveLink DTCs (migration 091).
- UK Imperial gallon standard (US 3.785 L vs UK 4.546 L) in Settings → System; volume and MPG conversions follow it.
- Bulk archive from the dashboard (multi-select) and scheduled auto-archive after N days of inactivity.
- HEIC/HEIF photo uploads convert to JPEG when pillow-heif is available; PostgreSQL full restore is blocked in the UI with restore instructions.

### Changed
- Tire add, edit and reading forms open in a side drawer, matching the rest of the app.
- Tire position is chosen with toggle buttons rather than a dropdown, and positions already tracked stay visible.
- Deleting a tire moved from the tire card to the edit drawer.
- Tire positions display as full names (Front Left, Spare) and are translatable.
- Vehicle type lists are ordered alphabetically by the label shown, in every language.
- Notification service tabs are ordered alphabetically.
- Trailer tow pairing is a summary card that opens a sidecar on click, matching the other Overview cards, instead of an inline form.
- Fuel records carry one canonical fuel type; the free-text field is gone and the value fills in from the vehicle (migration 089).
- CSV export schema v5 drops the duplicate "Fuel Type" column. Imports still read it from older files.

### Fixed
- Reminder pack loader rejects path-traversal `pack_id` values.
- LLM receipt parse is rate-limited and rejects oversized uploads/text.
- Matrix HTML payloads escape title/body and only link http(s) URLs.
- Inbound webhooks no longer return 403 on instances with authentication enabled.
- Webhook ingest token is accepted only via the `X-Webhook-Token` header, never in the query string, and is rate limited.
- Webhook and CSV-import fill-ups now sync the odometer log and invalidate cached dashboards.
- Reminders completed via webhook or a tire threshold use the `done` status, so they stay visible and can be reopened.
- Telegram inbound bot: replies now reach the user, and a bad command no longer triggers a redelivery loop. (Inbound commands are Telegram-only; the seven outbound notification backends are unaffected.)
- CSV import takes an explicit odometer unit and decimal separator instead of guessing, so imperial and European exports no longer import corrupted values.
- CSV import preserves the charge/fill timestamp, so two same-day sessions are no longer collapsed into one, and re-importing a file you corrected in the source app no longer creates duplicates.
- Saving a tire no longer erases its brand, model, size and DOT code; the tire tab now has separate Add and Edit actions.
- Backdated tire readings no longer overwrite the current tread depth.
- Tire tab now respects the imperial and metric unit preference, and its inputs are properly labelled.
- EV charge level and location can be cleared, and their validation errors now render.
- Adding a fuel record no longer fails when two odometer readings share a date.
- A tire delete that fails now reports the error instead of failing silently.
- Propane tank refills save again; a propane-only record no longer requires an odometer reading.
- Opening a fuel, DEF or propane record no longer rewrites its stored cost, or its volume from the tank size.
- Editing a propane record no longer duplicates the "Vendor:" line in its notes.
- Backups include the fuel type again.
- Unparseable text in a fuel volume field no longer breaks the cost calculation.
- Transferring a vehicle that has no current owner now assigns ownership instead of failing; the history shows the prior owner as Unassigned (migration 092); thanks [@sickkick](https://github.com/sickkick) (#150).

## [3.0.1] - 2026-08-15

### Fixed
- Forms now report validation errors on the field that caused them, instead of a bare `Request failed with status code 422` (#140).
- Numeric fields accept either decimal separator — `528,25` and `528.25` both work. (The window sticker's MSRP fields are not yet covered.)
- Optional numeric fields left blank now save as empty instead of being rejected (#140).
- Invalid text typed into a numeric field — like `abc`, or a comma decimal on a mismatched keyboard — is now reported instead of being silently discarded on save.
- Registering with a weak password now shows the actual reason on the password field, instead of `[object Object],[object Object]`.
- Error messages across the app no longer show raw text like `Request failed with status code 500`; 404s keep the backend's specific reason (e.g. "Recipient user not found") instead of a generic message.
- Service history PDF: repaired text overlap, clipping and column alignment, and the Description column now shows the actual service detail instead of "N/A" on every row; thanks [@SCDT95](https://github.com/SCDT95) (#145).
- Building the Docker image locally no longer takes ~18 minutes on many-core machines; the frontend build stage moved off Alpine to a glibc base.

## [3.0.0] - 2026-08-14

### Added
- Parts & supplies: light inventory for consumables — track purchases, usage, on-hand quantity, and average unit cost per supply; consume supplies inside a service visit (cost folds into the visit total); a per-vehicle "Supplies used" tab and a full history view. Household-shared catalog (#122).
- Torque Pro: ingest OBD2 telemetry and GPS from the Torque Pro Android app via a per-device upload URL, managed alongside WiCAN devices (#117).
- Trips & location: GPS-breadcrumb trips from Torque with a route map, a last-known-location card, and a per-vehicle location-tracking opt-out (#118).
- CSV exports of fuel and odometer records now follow your unit preference — an imperial account gets miles, gallons and price per gallon instead of metric (#128). The file records which units it uses, so re-importing it converts back correctly.
- The interface is now fully translatable — roughly 1,600 strings extracted across analytics, vehicle detail, wizards, modals, settings, notification setup, record forms, validation messages, dropdown options and server-supplied status values.
- German: complete translation of all six namespaces; thanks [@SCDT95](https://github.com/SCDT95) (#125, #126).
- Accent colour: pick from six UI accent colours in Quick Settings, saved to your account.
- ATV is now a selectable vehicle type.
- Engine-hours usage tracking for hour-metered vehicles (ATVs, side-by-sides, equipment) with full parity to distance — an hours history, fuel efficiency as fuel-per-hour and cost-per-hour, hours-based service records and reminders, analytics, the homepage widget, PDF reports and CSV import/export. A vehicle can now track distance and engine hours together (dual tracking).
- French (fr) translation — thanks [@roondar](https://github.com/roondar) (#132).
- Vehicle detail: standard and optional equipment are now editable in a slide-in sidecar (opened from the Equipment buttons next to Edit) — add and remove items, saved to the vehicle — replacing the read-only dropdown cards.
- Vehicle detail: Purchase, Sale and MSRP are combined into one editable Pricing card — edit purchase/sale dates and prices and the MSRP figures from a slide-in sidecar.

### Changed
- Translations: filled 74 keys that were missing from every language (engine-hours tracking, the hours analytics charts, and the vehicle card/sidecar editors) plus the 36 that left the dashboard in English — French is now complete.
- Polish, Russian and Ukrainian: fixed 23 screen titles that read "Title" in the local language (the garage heading showed "Tytuł"/"Заголовок" instead of "My Garage").
- Refreshed the interface onto a consistent design system — shared cards, forms, buttons, chips and tables with a single accent-driven theme.
- The vehicle "Maintenance" stat tile is now labelled "Reminders".
- The Fuel tab shows its sub-tab bar only when there's more than one sub-tab (e.g. DEF), instead of a lone "Fuel" entry that just repeated the tab.
- Redesigned the Address Book: category filter chips (with Gas Station and RV Park) replace the dropdown and the separate Gas Stations button, contact cards open an edit sidecar, and Add/Edit are slide-in panels.
- Redesigned the garage Analytics page: Cost by Category is a donut with a per-category breakdown, Running Costs by Vehicle reads cleaner without a scrollbar, and the spending-trend average lines now span the full range.
- Toggle switches now read as the accent colour when on and red when off, everywhere they appear; the Find POI "Use My Location" button is sized to its label.
- Settings → System Configuration: the Debug, "show both units" and mobile quick-entry checkboxes are now toggle switches.
- Settings → File Management: the Window Sticker enable and OCR checkboxes are now toggle switches, and the two cards use a masonry layout so the Window Sticker card sizes to its content instead of stretching.
- Settings → Integrations: enable checkboxes are now toggle switches, the NHTSA card takes a shield icon, provider Edit links use the accent colour, the CarComplaints and LiveLink "About" details moved into a help sidecar (opened by a question-mark button in each card's corner), and the layout stacks CarComplaints and LiveLink beside NHTSA with Shop Finder full-width.
- LiveLink settings now open in a slide-in sidecar instead of a centred modal, with every checkbox replaced by a toggle switch.
- Settings → Notifications: each provider's enable control and every per-event notification are now toggle switches, and the event groups are always expanded instead of hidden behind an accordion.
- Editing a vehicle now opens a slide-in sidecar from the vehicle page instead of a separate full-page form, and saving returns you straight to the vehicle without a page reload.
- The vehicle "Edit" panel is now "Vehicle Settings" and holds only the settings the info cards don't cover — nickname, type, usage tracking, fuel type, DEF, the window sticker and Torque Pro sources; everything else is edited by clicking the card that shows it.
- The window sticker moved off the vehicle Overview into Vehicle Settings, and uploading one now opens a slide-in sidecar instead of a centred modal.
- Torque Pro sources moved off the vehicle Overview into Vehicle Settings, replacing the "Connected Devices" card.
- Vehicle Details, Powertrain and Warranty cards now appear even when empty, so their fields can be filled in on a vehicle whose VIN didn't decode.
- Migration runner: squash (`REPLACES`) support plus a create_all↔migrations schema-parity diagnostic; reconciled long-standing schema drift (address_book NOT NULL tightening, dropped dead imperial columns, deduplicated indexes).

### Removed
- Maintenance templates: the retired feature and its endpoints are gone — application had been a no-op 410 since the schedule system was removed in 2.31.0.
- Dropped 14 unreachable components, schemas and types (~1790 lines) left behind by earlier refactors, along with the translation keys only they used.
- Settings → System Configuration: removed the light/dark theme selector — the theme toggle in the top bar is now the single control.

### Fixed
- Vehicle Analytics: fuel efficiency alerts are now translated and follow your unit preference. They were English prose with L/100km baked in, shown even on imperial accounts.
- Re-importing a CSV you exported no longer multiplies distances by 1.609 and volumes by 3.785. Every export since the extended fuel columns landed was being read back as if it were imperial (#128).
- Imported fuel records showed the wrong price per gallon on imperial accounts — $2.50/gal displayed as $0.66. Imports now record what the price is measured against, and a migration repairs existing rows (#128).
- Torque Pro and WiCAN setup URLs are now absolute, so they can be pasted into the device. They were emitted as bare paths like `/api/v1/torque/<token>/upload` (#129).
- LiveLink: revoking a Torque source or deleting a WiCAN device no longer fails with a server error once it has reported any data. Its telemetry, sessions and DTCs are kept.
- Vehicle Analytics: spending anomalies now use your configured currency and language. The sentence was composed server-side with a hardcoded "$" and English text, so it ignored both (#131).
- Fuel summary on hours-tracked vehicles no longer shows a distance-based cost-per-mile stat, and the imperial fuel rate now reads GPH.
- OIDC: login failed with "Failed to verify ID token" against providers whose issuer ends in a slash (Rauthy), because the saved issuer URL has it stripped. The `iss` claim is now checked against the discovery document.
- Theme: the `primary` colour token was never defined, so roughly 560 uses of `bg-primary` / `text-primary` / `border-primary` rendered uncoloured.
- Dates, numbers and units now follow the selected language rather than the browser's locale.
- Calendar: the month grid and weekday headers rendered in English for every language.
- Nearby places and shop finder: distances and the search radius ignored the unit preference.
- Analytics, vehicle wizard, window sticker and service line items: a hardcoded `$` is now formatted in the selected currency.
- Vehicle edit: switching language while editing silently discarded everything typed.
- Family management: the multi-user toggle showed the literal text `{t('modal.multiUserMode')} enabled` in its confirmation toast.
- Fuel defaults: saving a default payment method or trip type reported "Unit preference saved!".
- Pushover setup: the API token field lost the "/ App Token" half of its label.
- Notification and file settings: several field labels rendered in English even though their translations already existed.
- Several settings and fuel labels shipped different text than the code appeared to specify, from stale inline fallbacks.
- Toll transactions: the vendor-name lookup shadowed the translation function.
- Settings: switching auth mode away from "none" silently failed to save.
- Settings: changing an unrelated setting (timezone, debug) no longer rewrites the OIDC configuration.
- Reminders: the notification scheduler could crash on a later run once any reminder had been notified, from a naive vs timezone-aware timestamp comparison.
- Deleting a service visit no longer leaves its auto-synced odometer reading behind as an orphaned record.
- Pop-up notifications raised while a slide-in panel is open are now announced by screen readers and can be dismissed.
- Migration 079 left a stray comma that could break SQLite startup with `near ",": syntax error` and stall the migrations behind it (caught in 3.0.0-rc2); thanks [@SCDT95](https://github.com/SCDT95) (#137).
- PostgreSQL: migrations 054/055 no longer create duplicate foreign keys against a `create_all` baseline (supported-dialect correctness fix; SQLite unaffected).

### Security
- Settings: sensitive values (OIDC client secret, notification tokens, SMTP password, POI API keys) are masked as `********` in API responses; saving a masked value keeps the stored secret.
- Bump `cryptography` 48.0.1 → 50.0.0 (GHSA Bleichenbacher oracle in PKCS#7 `EnvelopedData`; unused here, alert cleanup).
- Analytics: sanitize `vin` and exception text in the PDF-export error logs (CodeQL `py/log-injection`).
- Frontend build: drop the `existsSync` check-then-read in the service-worker font injector (CodeQL `js/file-system-race`).

### Build
- Bump backend deps: fastapi 0.138.2 → 0.141.1, granian 2.7.8 → 2.8.1, ruff 0.15.20 → 0.16.1, joserfc, matplotlib, pandas, pandas-stubs, pillow-heif.

## [2.31.0] - 2026-07-15

### Added
- Fuel: optional **Rebate** field (points, discounts, cash back) next to Total Cost; Total Cost then stores the net paid (price × volume − rebate), so all cost surfaces and CSV/JSON export/import reflect it (migration 067).
- Settings: Brazilian timezones in the System timezone dropdown — 12 IANA zones covering Brazil's UTC-2/-3/-4/-5 offsets; thanks [@sigrist](https://github.com/sigrist) (#112).
- OIDC: `MYGARAGE_TRUSTED_HOSTS` allow-lists a self-hosted issuer that resolves to a private/LAN IP (split-horizon DNS), relaxing the SSRF private-IP block for those hosts only.
- Address Book: mark/unmark a contact as a gas station in the editor (checkbox); previously only fuel-record quick-add could set it.
- Reverse proxy: `MYGARAGE_ROOT_PATH` serves MyGarage under a URL subpath (e.g. `/mygarage`) behind a prefix-stripping proxy — OIDC, PWA, media, and deep-links included; no image rebuild required (#107).
- Preferences: per-user 12-hour / 24-hour time format (Settings → System, default 12-hour), applied to every displayed time and the fuel fill-up time entry.
- i18n: Brazilian Portuguese (pt-BR) translation — thanks [@FabioCastilho](https://github.com/FabioCastilho).
- Vehicles: `fuel_type`/`fuel_type_secondary` are normalized and validated against the canonical vocabulary on create/update; a migration backfills legacy mixed-case/alias values in place.
- DEF: diesel-only gates on record create/update, tank capacity, fuel-sync, and CSV import — non-diesel vehicles get a 400 instead of accepting spurious DEF data; full-backup restore stays exempt so a user's own archive always restores completely; the DEF tab renders read-only (history visible, add/edit hidden) for non-diesel vehicles.
- LiveLink: a conservative param-class inference catalog classifies new telemetry parameters at registration and backfills existing rows via migration, activating range/rate-of-change validation for previously-unvalidated PIDs.
- LiveLink: threshold-breach alerts now honor the existing alert-cooldown admin setting instead of firing on every breaching frame.
- Notifications: DEF-low Discord alert — a daily check compares the latest DEF fill level against a configurable threshold (default 25%) with crossing-based dedup; threshold is configurable in Settings > Notifications.

### Changed
- Fuel tracking (fuel, DEF, propane) is now its own primary vehicle tab instead of a Maintenance sub-tab; `?tab=fuel/def/propane` deep-links still work (#116).
- Maintenance templates: `POST /api/maintenance-templates/apply` returns 410 Gone — application had been a silent no-op since the schedule system was removed; use Reminders instead.

### Fixed
- Translations: the PWA install prompt, Shop Finder, the notification setup forms, and the add-station dialog showed raw keys (`installPrompt.title`) instead of text — 32 strings were missing from every language.
- Translations: Polish, Russian, and Ukrainian are complete again — the fuel Rebate field, fill-up date/time, and the gas-station address-book fields were English-only.
- Fuel: editing a fill-up now shows the station it was saved with, and retyping one replaces it (#108).
- Fuel: editing a "one-time visit" station no longer adds it to the address book (#108).
- Export: the fuel CSV "Station" column now shows the station name for address-book stations (#108).
- Quick Entry: no longer shows "No vehicles" on a cold app launch when the account has them — the vehicle list is fetched fresh (no longer service-worker cached) and retries instead of dead-ending (#114).
- Fuel economy: partial fill-ups between two full tanks now count toward the next full tank's L/100km across every surface (record, average, garage card, widget, Analytics) instead of being ignored (#113).
- Mobile layout: the Home and Fuel History action buttons no longer overflow the viewport — both toolbars stack/wrap on narrow screens instead of forcing a single fixed-width row (#115).
- Analytics: the CSV and PDF export buttons are now a single "Export" dropdown, so the header no longer runs off narrow screens.
- Settings: the section tabs now use the same responsive layout as the vehicle sub-tabs (icons-only on mobile) instead of a single row that overflowed.
- PWA: serve `sw.js`, `manifest.json`, and the SPA shell with `Cache-Control: no-cache` so CDN edge caches (e.g. Cloudflare) can't pin a stale service worker or index across deploys.
- Address Book: State/region field accepts non-US codes (e.g. VIC, NSW) up to 50 chars — editor and fuel quick-add now agree (#108).
- Address Book: unify the gas-station tag on `gas_station` (FATAL migration 065) so the Gas-Stations filter, autocomplete ranking, and vendor-sync exclusion all match; quick-add-created stations are now correctly excluded from vendor sync (#108).
- Fuel: the fill-up time field follows the 12h/24h preference (12-hour has an explicit AM/PM selector) and drops the redundant separate date, replacing the locale-dependent native widget (#109).
- i18n: define 35 `common` keys referenced app-wide but missing from the English source, so form and table labels no longer render as raw keys (all five languages).
- Startup: ignore the `MYGARAGE_PORT=tcp://<ip>:<port>` service-link variable Kubernetes injects for a Service named `mygarage`; the app falls back to the default port instead of crashing on boot (#102).
- Vehicle delete: enable SQLite FK enforcement (`PRAGMA foreign_keys=ON`) and use an ORM delete so child rows cascade on both engines — deleting a vehicle no longer orphans its history (re-adding the same VIN silently resurrected it).
- Vehicle delete: remove the vehicle's photo/document directories and attachment rows+files from disk.
- Backup: full backups snapshot SQLite via the Online Backup API instead of copying the live WAL-mode files (torn-copy risk; db member now self-contained).
- Restore: stale `-wal`/`-shm` sidecars are removed so an old WAL can't replay over the restored database.
- Fuel economy: the vehicle-wide L/100km average no longer bridges across missed fill-ups (understated consumption); widget consumption gets the same guard.
- DEF analytics: consumption rate excludes the final unconsumed purchase (rate was overstated ~N/(N-1)).
- Users: admin user-delete pre-cleans share/transfer references so FK-enforcing engines accept it.
- Analytics: the vehicle Analytics page's DEF consumption card uses the same audited calculation as the DEF tab (a duplicate formula asserted a rate from insufficient data).
- Vehicles: clearing `fuel_type` on edit now actually clears the field instead of being silently dropped from the update payload.
- Vehicles: VIN-decode prefill uses the server-normalized fuel type instead of the raw NHTSA string.

### Removed
- Migration 060: drop the dead `tsbs` and `vincario_*` tables (`tsbs` still referenced a table dropped in migration 040 — an FK-mismatch landmine under enforcement).

## [2.30.0] - 2026-06-28

### Added
- Widget API: new metric-native `/api/v2/widget/*` exposing both metric and imperial units per vehicle (superset of the legacy `/api/widget/*`).
- LiveLink: pull WiCAN SD-card telemetry into MyGarage to backfill offline gaps (auto on device reconnect + manual admin trigger).

### Fixed
- Auth: stop redirecting `auth_mode=none` users to the login page (#98).
- LiveLink: unify telemetry param_key casing across MQTT/HTTPS ingest (uppercase canonical), ending duplicate per-PID streams; migration merges existing rows.
- SQLite: enable WAL mode + 30s busy_timeout to stop "database is locked" errors under concurrent MQTT/scheduler/request writes.
- LiveLink: commit SD backfill inserts in batches (500) so a large pull doesn't hold the SQLite write lock for the entire operation.
- LiveLink: drop WiCAN frame-metadata params (`TS`, `TIMESTAMP`) at every ingest path — they aren't telemetry and flooded storage (existing rows purged).

### Security
- Bump `pydantic-settings` 2.14.1 → 2.14.2 (GHSA symlink-traversal in `NestedSecretsSettingsSource`; unused here, alert cleanup).
- LiveLink: sanitize `device_id` in SD-backfill task logs (CodeQL `py/log-injection`).

## [2.29.0] - 2026-06-20

### Fixed
- LiveLink: track-aware WiCAN firmware checks (OBD vs PRO).

### Added
- Docs: LiveLink setup guide covering primary + failover webhook configuration.

### Security
- Frontend: pin transitive deps via `overrides` to clear `bun audit` (brace-expansion, postcss, undici, form-data, js-yaml, @babel/core).

### Build
- Frontend: add `ESNext.Temporal` to tsconfig `lib` for the temporal-polyfill 1.0 global types.

### Dev Dependencies
- **@playwright/test**: 1.60.0 → 1.61.0
- **@tailwindcss/vite**: 4.3.0 → 4.3.1
- **@types/react**: 19.2.15 → 19.2.17
- **@typescript-eslint/eslint-plugin**: 8.59.4 → 8.61.1
- **@typescript-eslint/parser**: 8.59.4 → 8.61.1
- **@vitest/coverage-v8**: 4.1.7 → 4.1.9
- **@vitest/ui**: 4.1.7 → 4.1.9
- **eslint**: 10.4.0 → 10.5.0
- **eslint-plugin-react-refresh**: 0.5.2 → 0.5.3
- **pandas-stubs**: 3.0.0.260204 → 3.0.3.260530
- **pyright**: 1.1.409 → 1.1.410
- **pytest**: 9.0.3 → 9.1.1
- **ruff**: 0.15.14 → 0.15.18
- **tailwindcss**: 4.3.0 → 4.3.1
- **typescript-eslint**: 8.59.4 → 8.61.1
- **vite**: 8.0.14 → 8.0.16
- **vitest**: 4.1.7 → 4.1.9

### App Dependencies
- **@googlemaps/js-api-loader**: 2.0.2 → 2.1.1
- **@tanstack/react-query**: 5.100.14 → 5.101.0
- **@tanstack/react-query-devtools**: 5.100.14 → 5.101.0
- **aiosmtplib**: 5.1.0 → 5.1.1
- **axios**: 1.16.1 → 1.18.0
- **date-fns**: 4.3.0 → 4.4.0
- **fastapi**: 0.136.3 → 0.138.0
- **cryptography**: 46.0.7 → 48.0.1
- **starlette**: 1.0.1 → 1.3.1
- **i18next**: 26.2.0 → 26.3.1
- **joserfc**: 1.6.8 → 1.7.1
- **lucide-react**: 1.16.0 → 1.21.0
- **matplotlib**: 3.10.9 → 3.11.0
- **pillow-heif**: 1.3.0 → 1.4.0
- **python-multipart**: 0.0.29 → 0.0.32
- **react**: 19.2.6 → 19.2.7
- **react-dom**: 19.2.6 → 19.2.7
- **react-hook-form**: 7.76.1 → 7.79.0
- **react-is**: 19.2.6 → 19.2.7
- **react-router-dom**: 7.15.1 → 7.18.0
- **reportlab**: 4.5.1 → 5.0.0
- **slowapi**: 0.1.9 → 0.1.10
- **sqlalchemy**: 2.0.50 → 2.0.51
- **temporal-polyfill**: 0.3.2 → 1.0.1

### HTTP Servers
- **granian**: 2.7.4 → 2.7.6

## [2.28.0] - 2026-05-30

### Security
- Vehicle delete/transfer, identity-metadata edits, archive/unarchive/visibility, and window-sticker upload/edit/delete are now OWNER-only — a write-share can no longer perform them (D-2/D-3/D-8)
- Child-record writes (trailer, photos, maintenance-template apply/delete, DTC annotate/clear, spot-rental billing) now require a write-share, not just any share (D-4)
- Closed IDORs: transfer-history and spot-rental-billing gate vehicle access before querying
- LiveLink global infra (settings, ingestion token, MQTT, parameter defs, firmware, global device list) is admin-only; per-device ops require ownership of the device's linked vehicle, and relink checks both the current and target VIN (D-5)
- `GET /api/dashboard` and `GET /api/vehicles/archived/list` (plus archive/unarchive/visibility) switch `optional_auth` → `require_auth`, closing the local/oidc no-token fail-open
- CSV export fields are sanitized against spreadsheet formula injection (string-only; numeric cells preserved)
- File uploads reject content/declared-type magic-byte mismatches (400) instead of logging and storing; photos are decoded before the disk write; attachment/document configs are strict; window-sticker uploads gain MIME + magic-byte checks
- LiveLink ingest endpoint gains an in-app body-size cap (413) via pure-ASGI middleware
- POI TomTom API key sent as a request header (not a query param) so it can't leak via error-path logs
- MQTT subscriber sanitizes the decoded broker payload before debug logging

### Changed
- Security tripwire rewritten from greps to a stdlib-`ast` checker (`backend/tools/authz_tripwire.py`) inspecting call args, decorators, the service layer, and a one-level call graph
- Settings → Integrations: the LiveLink panel is shown only to admins (matches the admin-only infra endpoints)

### Fixed
- Service worker: route document-destination requests (browser/Cloudflare speculative prefetch of SPA routes like `/vehicles/{vin}`) through the navigation fallback, so a cancelled/transient prefetch no longer surfaces as an "Uncaught (in promise) Failed to fetch"

## [2.27.2] - 2026-05-27

### Security
- Bump FastAPI floor to >=0.136.3 to pull Starlette >=1.0.1 (CVE-2026-48710 BadHost header auth bypass)

### Fixed
- Restore `console.error` in ErrorBoundary so render failures surface in dev tools
- Add backdrop click-to-close on FormModalWrapper to prevent invisible overlay from blocking all clicks
- Add 5-second timeout on service worker navigation fetches to prevent indefinite hangs

## [2.27.1] - 2026-05-25

### Added
- `GET /api/auth/oidc/config/admin` returns the canonical admin OIDC config; `client_secret` is masked with the literal `"********"` placeholder when stored
- `PUT /api/auth/oidc/config/admin` writes the OIDC config atomically; empty `client_secret` preserves the stored value, trailing slashes on `issuer_url` are stripped
- `MYGARAGE_LOG_PRETTY=true` switches container logs to the Rich-formatted compact `[HH:MM:SS] LEVEL  message` layout used by TideWatch and VulnForge

### Changed
- `POST /api/auth/oidc/test` now returns the canonical `{ok, error, detail, issuer, algorithms_supported}` envelope per the homelab OIDC settings contract
- OIDC settings modal: Issuer URL helper text corrected (the app appends `/.well-known/openid-configuration` itself), Callback URL display has a copy button, test result renders the canonical envelope
- Settings save now sends OIDC fields to the dedicated admin endpoint so the `client_secret` cannot be inadvertently cleared via the bulk `/settings/batch` upsert
- Granian access-log healthcheck filter now matches on the exact request path and lets failures (HTTP >= 400) through, replacing the loose substring check that previously also swallowed `/health-status` and similar

### Security
- OIDC login flow now uses PKCE S256 (RFC 7636); `code_verifier` persisted on `oidc_states` and sent in the token exchange.
- ID token verifier explicitly allowlists `EdDSA` and `RS256` algorithms.

## [2.27.0] - 2026-05-24

### Added

- Extended fuel tracking (#69): optional fuel-up time, fueling station with autocomplete and one-time-visit toggle, driver, payment method, trip type, outside temperature, and trip-computer (OBC) values on every fill-up.
- "Auto-fill from last drive" button on the fuel form pulls OBC values from the most recent matching LiveLink drive session.
- Per-user default payment method and trip type under Settings → System.
- "Gas Stations" filter on the Address Book page.
- Vehicles now track a secondary fuel type (PHEV / flex / dual-fuel), populated from NHTSA. Multi-fuel vehicles get a per-fillup fuel-type dropdown.
- Inline "+ Add to address book" action and an X clear button on the station autocomplete.
- Pagination on the fuel records list (50 per page, prev/next).
- Manual address search on the POI Finder, alongside "Use my location".
- VIN duplicate check fires on field blur during vehicle add.
- OBC trip duration field accepts `HH:MM` and `HH:MM:SS` in addition to seconds.
- Fuel records CSV export now includes every v2.27.0 column. Schema bumped 3 → 4 (additive).
- CSV fuel import reads the `Fuel Type` column with locale-aware normalization.

### Changed

- Fuel record save now runs as a single transaction across station resolution, odometer sync, and DEF sync — no more partial writes on failure.
- Gas-station address-book entries no longer create vendor records.
- Fuel records now require both an odometer reading and a fuel amount. `missed_fillup` is the explicit escape hatch for partial entries.
- `/assets/*` static files ship `Cache-Control: public, max-age=31536000, immutable` (Vite hashes the filenames).
- Photo and thumbnail endpoints ship `Cache-Control: private, max-age=31536000, immutable`.
- `AuthContext` dispatches `/settings/public` and `/auth/me` in parallel via `Promise.allSettled` instead of sequentially.
- LiveLink status polling (5s detail / 30s widget) pauses while the tab is hidden.
- README Bun badge now auto-updates from `.bun-version` instead of hardcoding the version.

### Fixed

- Migration 054 failed on PostgreSQL (#69): `DATETIME` and `ADD CONSTRAINT IF NOT EXISTS` are not valid PG syntax. Now dialect-aware.
- Polish/Ukrainian/Russian fuel types (e.g. `Benzyna`, `Дизель`, `Газ`) silently mapped to `other` instead of the right canonical value.
- Vehicle add/edit form rendered free-text for fuel type instead of a dropdown.
- Stations saved from POI search were not selectable in the fuel-record form (filter mismatch).
- Deleting a fuel record left an orphan synced entry on the mileage timeline. Migration 055 adds a proper FK with cascade and cleans up existing orphans.
- "Per volume" / "per weight" labels, the outside-temperature label (°C / °F), and the POI search radius now respect the user's unit preference. Imperial users type Fahrenheit; canonical Celsius storage is unchanged.
- Service worker no longer pins to a hardcoded cache name — caches are namespaced by `APP_VERSION` so stale shells are evicted on activate.
- Service worker asset fetches retry 3× with exponential backoff before surfacing the error, covering the backend cold-start window.
- Service worker no longer precaches `/` or `/index.html` (stale references to old chunk hashes after deploys).
- Service worker no longer caches photo/attachment/document/backup/realtime responses — `response.clone()` was stalling user fetches behind the CacheStorage write.
- Custom middleware (`SecurityHeaders`, `RequestID`, `CSRFProtection`) rewritten as pure ASGI so streaming responses no longer buffer through `BaseHTTPMiddleware`'s asyncio queue.
- Removed `SlowAPIMiddleware`; per-route `@limiter.limit(...)` decorators still enforce limits, and the global `default_limits` floor is already provided by Traefik's `common-rates` chain.
- PG integration tests now run in CI under the docker-compose.test.yml sidecar (#77 — wired via `pg-migrations-pytest-path` covering both `tests/migrations/` and `tests/integration/`).

### Dockerfile Dependencies

- **oven/bun**: 1.3.12-alpine → 1.3.14-alpine

## [2.26.4] - 2026-04-25

### Fixed

- DEF and propane records displayed canonical liters as gallons on imperial accounts, and the DEF edit form showed canonical $/L in the $/gal field. Same regression as the fuel fix in v2.26.3.
- Propane records were saved with `price_basis='per_tank'` while the form's UI and math were per-volume, so per-record price lookups were inconsistent with the rest of the app's metric-canonical storage. New saves now use `per_volume`; legacy records lazy-migrate on next edit.

## [2.26.3] - 2026-04-25

### Fixed

- Fuel record price/gal displayed and saved as raw $/L on imperial accounts (regression from #67 in v2.26.2).
- Fresh installs failed at migrations 038 and 048: `Base.metadata.create_all` produces the post-#67 canonical schema (`odometer_km`, `due_mileage_km`), but those migrations tried to create indexes on the now-removed legacy columns (`mileage`, `due_mileage`). Added column-existence guards so a fresh install completes all 53 migrations on both PostgreSQL and SQLite. Existing installs are unaffected (already-applied migrations stay skipped via `schema_migrations`).

## [2.26.2] - 2026-04-25

### Added

- Widget API keys and read-only `/api/widget/*` endpoints for gethomepage integration. Users can generate per-user keys from **Settings → Integrations → API Keys** and poll `summary`, `vehicles`, and `vehicle/{vin}` for tile data. Keys are SHA-256 hashed at rest, revocable, and scoped to either all of the user's vehicles or a selected subset (ownership is re-checked at every request). Requires `auth_mode=local` or `oidc`.
- Stale badge on API keys that haven't been used in 90+ days.

### Changed

- Login screen now shows the SSO button and a "Continue with password" toggle when OIDC is enabled, instead of rendering both options simultaneously.
- Integrations tab: "Homepage / Widget API Keys" renamed to "API Keys" with consumer-agnostic copy; panel redesigned to match the rest of Settings and spans the full row inside the integrations grid.

### Fixed

- Currency symbol now respects the user's currency preference across forms, lists, analytics charts, and PDF reports (#68).
- Storage flipped to SI-metric canonical (km, L, kg, L/100km). Metric users no longer lose precision on round-trips and fuel cost/volume/price math now agrees end to end (#67). Legacy widget API and v2 backups continue to work.
- About page rendered raw i18n keys (`about.tagline`, `about.whatIsTitle`, etc.) instead of translated strings — added the missing `about` block to `common.json` across all four locales (en/pl/ru/uk).
- Migration 053 (#67) refused to start on databases retaining frozen audit backup tables (`*_records_backup*`) left by older migrations. The preflight scan now skips backup-named tables since they're not part of the active schema and their imperial column references are intentional historical snapshots.
- Computed fuel economy (L/100 km) was serializing as null on `/api/vehicles/{vin}/fuel` responses — the route was setting the legacy `mpg` dict key while the response schema only declared `l_per_100km` (#67).
- Missing translations on Address Book, Find POI, and the login footer — pages previously rendered raw i18n keys (`addressBook.title`, `poiFinder.title`, `auth.tagline`).
- API-key timestamps showing "just now" on hours-old rows. Timestamps across widget keys, drive sessions, DTCs, photos, archived vehicles, transfers, backups, and telemetry charts now render at the correct wall-clock time regardless of the user's timezone.
- Insurance and warranty expiry filters and family-dashboard service dates were off-by-one day for users west of UTC.

## [2.26.1] - 2026-04-13

### Dockerfile Dependencies
- **oven/bun**: 1.3.11-alpine → 1.3.12-alpine

### Dev Dependencies
- **@typescript-eslint/eslint-plugin**: 8.58.0 → 8.58.2
- **@typescript-eslint/parser**: 8.58.0 → 8.58.2
- **@vitest/coverage-v8**: 4.1.2 → 4.1.4
- **@vitest/ui**: 4.1.2 → 4.1.4
- **autoprefixer**: 10.4.27 → 10.5.0
- **globals**: 17.4.0 → 17.5.0
- **jsdom**: 29.0.1 → 29.0.2
- **pyright**: 1.1.400 → 1.1.408
- **pytest**: 9.0.2 → 9.0.3
- **typescript-eslint**: 8.58.0 → 8.58.2
- **vite**: 8.0.3 → 8.0.8
- **vitest**: 4.1.2 → 4.1.4

### App Dependencies
- **@schedule-x/calendar**: 4.3.1 → 4.4.0
- **@schedule-x/calendar-controls**: 4.3.1 → 4.4.0
- **@schedule-x/events-service**: 4.3.1 → 4.4.0
- **@schedule-x/theme-default**: 4.3.1 → 4.4.0
- **@tanstack/react-query**: 5.96.2 → 5.99.0
- **@tanstack/react-query-devtools**: 5.96.2 → 5.99.0
- **authlib**: 1.6.9 → 1.6.10
- **axios**: 1.14.0 → 1.15.0
- **i18next**: 26.0.3 → 26.0.4
- **lucide-react**: 1.7.0 → 1.8.0
- **pydantic**: 2.12.5 → 2.13.0
- **python-multipart**: 0.0.22 → 0.0.26
- **react**: 19.2.4 → 19.2.5
- **react-dom**: 19.2.4 → 19.2.5
- **react-is**: 19.2.4 → 19.2.5
- **react-router-dom**: 7.14.0 → 7.14.1

### HTTP Servers
- **granian**: 2.7.2 → 2.7.3

## [2.26.0] - 2026-04-05

### Changed
- Replace react-big-calendar with Schedule-X — native TypeScript, React 19 support, zero lodash dependency, resolves all 9 npm audit vulnerabilities

### Fixed
- Add missing i18n translation keys for File Management, Integrations, Notifications, and Backup & Restore settings tabs
- Fix stale closure in calendar event fetching that caused "Failed to load calendar events" on filter changes

### Security
- Restrict all backup API endpoints to admin-only access
- Fix information leakage via raw exception text in HTTP error responses
- Fix broken admin password reset endpoint (ImportError on every call)
- Enforce magic byte validation for photo uploads
- Reject privileged fields (`is_admin`, `is_active`) on self-update endpoint
- Reduce JWT session lifetime from 24h to 2h; centralize JWT, cookie, and CSRF expiry from single config value
- Sanitize ~70 logger call sites to prevent log injection via usernames, device IDs, emails, and filenames
- Redact structured data from logs (OCR output, OIDC token responses, settings dicts)
- Document `MYGARAGE_SECRET_KEY` environment variable override in startup logs and settings UI

### Dev Dependencies
- **@playwright/test**: 1.58.2 → 1.59.1
- **@typescript-eslint/eslint-plugin**: 8.57.2 → 8.58.0
- **@typescript-eslint/parser**: 8.57.2 → 8.58.0
- **@vitest/coverage-v8**: 4.1.1 → 4.1.2
- **@vitest/ui**: 4.1.1 → 4.1.2
- **eslint**: 10.1.0 → 10.2.0
- **ruff**: 0.15.7 → 0.15.9
- **typescript-eslint**: 8.57.2 → 8.58.0
- **vite**: 8.0.2 → 8.0.3
- **vitest**: 4.1.1 → 4.1.2

### App Dependencies
- **@tanstack/react-query**: 5.95.2 → 5.96.2
- **@tanstack/react-query-devtools**: 5.95.2 → 5.96.2
- **axios**: 1.13.6 → 1.14.0
- **fastapi**: 0.135.2 → 0.135.3
- **i18next**: 25.10.9 → 26.0.3
- **i18next-http-backend**: 3.0.2 → 3.0.4
- **lucide-react**: 1.6.0 → 1.7.0
- **pandas**: 3.0.1 → 3.0.2
- **pillow**: 12.1.1 → 12.2.0
- **react-hook-form**: 7.72.0 → 7.72.1
- **react-i18next**: 16.6.6 → 17.0.2
- **react-router-dom**: 7.13.2 → 7.14.0
- **recharts**: 3.8.0 → 3.8.1
- **sqlalchemy**: 2.0.48 → 2.0.49

## [2.25.2] - 2026-03-31

### Added
- Community translations for Polish, Russian, and Ukrainian (thanks [@f0rZzZ](https://github.com/f0rZzZ))
- Interpolation variable validation in `validate-translations` script

### Fixed
- E2E test fixture to pin English locale and prevent cross-test language contamination

## [2.25.1] - 2026-03-26

> **Warning -- Backup Recommended:** Back up your data directory before updating. This release includes changes to static file serving that affect translation loading.

### Fixed
- Fix settings i18n namespace mismatch and missing `/locales` static mount -- Settings.tsx used wrong i18n namespace ('common' instead of 'settings'), causing raw translation keys to render; backend also never mounted `/locales` as a static path, so non-English translation files were unreachable
- Remove deprecated `ignoreDeprecations` from tsconfig.json (TypeScript 6 compatibility cleanup)

## [2.25.0] - 2026-03-26

### Dev Dependencies
- **@tailwindcss/vite**: 4.2.1 → 4.2.2
- **@typescript-eslint/eslint-plugin**: 8.57.1 → 8.57.2
- **@typescript-eslint/parser**: 8.57.1 → 8.57.2
- **@vitest/coverage-v8**: 4.1.0 → 4.1.1
- **@vitest/ui**: 4.1.0 → 4.1.1
- **eslint**: 10.0.3 → 10.1.0
- **jsdom**: 29.0.0 → 29.0.1
- **pytest-cov**: 7.0.0 → 7.1.0
- **ruff**: 0.15.4 → 0.15.7
- **tailwindcss**: 4.2.1 → 4.2.2
- **typescript**: 5.9.3 → 6.0.2
- **typescript-eslint**: 8.57.1 → 8.57.2
- **vite**: 8.0.0 → 8.0.2
- **vitest**: 4.1.0 → 4.1.1

### App Dependencies
- **@tanstack/react-query**: 5.90.21 → 5.95.2
- **@tanstack/react-query-devtools**: 5.91.3 → 5.95.2
- **fastapi**: 0.135.1 → 0.135.2
- **lucide-react**: 0.577.0 → 1.6.0
- **pymupdf**: 1.27.2 → 1.27.2.2
- **react-hook-form**: 7.71.2 → 7.72.0
- **react-router-dom**: 7.13.1 → 7.13.2

### Dockerfile Dependencies
- **oven/bun**: 1.3.10-alpine → 1.3.11-alpine

### Added
- Per-user language preference with react-i18next (English, Polish, Ukrainian, Russian)
- Per-user currency preference (16 currencies) with locale-aware formatting
- Language and currency selectors in Settings
- ESLint guards against hardcoded currency/locale strings
- Playwright E2E tests for language/currency switching
- OpenAPI-generated TypeScript types: frontend types are now auto-generated from backend Pydantic schemas via `openapi-typescript`, eliminating manual type drift
- CI freshness gate (`check-api-types` job) ensures generated types stay in sync with backend schemas
- Per-line-item service categories with category-aware suggestion combobox
- Vehicle reminders system (date, mileage, both, smart modes) with inline creation from service visits
- Reminders sub-tab in Tracking tab with filter views and done/dismiss actions
- Diff-based service visit line item editing (preserves IDs for reminder FKs)
- Calendar and dashboard now powered by reminders instead of maintenance schedule

### Fixed
- Fix service_line_items table schema lost during migration 049 (restore PK, autoincrement, FKs, constraints)
- Fix Vite 8 build failure: convert `manualChunks` from object to function for Rolldown compatibility

### Removed
- Maintenance schedule system (tables, routes, services, frontend components)
- Vendor price history system (schedule-dependent)
- Visit-level service category selector (auto-derived from line items)

## [2.24.1] - 2026-03-16

### Fixed
- Standardize all datetime handling to naive UTC, fixing CSRF token insert failures and device offline check crashes

## [2.24.0] - 2026-03-15

### Security
- Enforce vehicle ownership checks on all VIN-scoped routes (65+ routes across 13 files)
- Add bounded `Query()` validation to all pagination parameters to prevent DoS

### Added
- TanStack Query v5 for frontend data fetching with automatic caching and cache invalidation
- 9 query/mutation hook files for all vehicle-scoped record types
- `FormModalWrapper` shared component for consistent modal UI
- `useFormSubmit` hook for standardized form error handling
- 167 new unit tests (16 Zod schema suites, vehicle archive routes, analytics routes)
- 18 new E2E Playwright tests (vehicle lifecycle, fuel records, tab navigation)
- Non-admin user test fixture for multi-user authorization testing
- CI tripwire to catch raw vehicle existence checks in route files

### Changed
- Extract 6 backend service classes (warranty, insurance, tax, toll, recall, spot rental)
- Split `services/oidc.py` (939 lines) into 7-file package
- Split `services/analytics_service.py` (826 lines) into 7-file package
- Migrate all 14 list components from manual useState/useEffect to TanStack Query hooks
- Migrate 14 form components from raw `api.post`/`api.put` to TanStack Query mutation hooks for automatic cache invalidation
- Adopt `FormModalWrapper` in 5 more form components (NoteForm, RecallForm, TollTagForm, TollTransactionForm, ServiceVisitForm)
- Expand `FormModalWrapper` with icon, footer, isOpen, and zIndex props; adopt in OIDCModal and LocalAuthModal
- Migrate document upload to TanStack Query mutation hook for automatic cache invalidation
- Consolidate `formatDateForInput` from 9 local copies to shared `dateUtils.ts` import

### Removed
- Delete unused `ServiceAttachmentUpload.tsx` (dead code, zero imports)

### Fixed
- Fix PostgreSQL `strftime()` error on toll transaction monthly summary ([#48](https://github.com/homelabforge/mygarage/issues/48))
- Fix fuel log edit not saving on diesel/DEF-enabled vehicles due to NaN validation ([#49](https://github.com/homelabforge/mygarage/issues/49))
- Fix DEF tracking toggle not persisting when disabled ([#50](https://github.com/homelabforge/mygarage/issues/50))
- Fix PostgreSQL crash on telemetry upsert (hardcoded SQLite dialect import)
- Fix system-info endpoint returning wrong DB size and unredacted URL on PostgreSQL
- Fix backup/restore assuming SQLite file paths on PostgreSQL
- Fix toll transaction response type mismatch (`transaction_date` vs `date` alias from backend)
- Fix 4 PostgreSQL migration failures: transaction-aborting try/except in 011, stale FK in 024, missing table guard in 025, boolean/integer mismatch in 027/034/036/042 ([#42](https://github.com/homelabforge/mygarage/issues/42))

### App Dependencies
- **@tanstack/react-query**: added (5.90.21)
- **@tanstack/react-query-devtools**: added (5.91.3)

## [2.23.2] - 2026-03-14

### Fixed
- Fix PostgreSQL migrations failing with `UndefinedColumnError` after container upgrade ([#42](https://github.com/homelabforge/mygarage/issues/42))
- Fix metric mileage validation error when editing fuel, odometer, and DEF records ([#43](https://github.com/homelabforge/mygarage/issues/43))
- Fix setting vehicle main photo returning 404 ([#44](https://github.com/homelabforge/mygarage/issues/44))
- Fix metric units showing imperial labels and values in fuel, DEF, and propane summary cards ([#45](https://github.com/homelabforge/mygarage/issues/45))
- Fix fuel economy trend chart plotting MPG values while labeled as L/100km ([#46](https://github.com/homelabforge/mygarage/issues/46))

### Security
- Fix 8 dev dependency vulnerabilities (rollup, undici, flatted) via overrides

### App Dependencies
- **aiomqtt**: 2.5.0 → 2.5.1
- **authlib**: 1.6.8 → 1.6.9
- **fastapi**: 0.134.0 → 0.135.1
- **lucide-react**: 0.575.0 → 0.577.0
- **pymupdf**: 1.27.1 → 1.27.2
- **recharts**: 3.7.0 → 3.8.0
- **sqlalchemy**: 2.0.47 → 2.0.48

## [2.23.1] - 2026-03-11

### Fixed
- Fix local auth login failing over plain HTTP due to cookie `Secure` flag being unconditionally set in production ([#35](https://github.com/homelabforge/mygarage/issues/35))

## [2.23.0] - 2026-02-28

### Dev Dependencies
- **@tailwindcss/vite**: 4.2.0 → 4.2.1
- **@typescript-eslint/eslint-plugin**: 8.56.0 → 8.56.1
- **@typescript-eslint/parser**: 8.56.0 → 8.56.1
- **autoprefixer**: 10.4.24 → 10.4.27
- **eslint**: 10.0.1 → 10.0.2
- **eslint-plugin-react-refresh**: 0.5.0 → 0.5.2
- **ruff**: 0.15.2 → 0.15.4
- **tailwindcss**: 4.2.0 → 4.2.1
- **typescript-eslint**: 8.56.0 → 8.56.1

### App Dependencies
- **axios**: 1.13.5 → 1.13.6
- **fastapi**: 0.129.2 → 0.134.0
- **matplotlib**: 3.10.0 → 3.10.8
- **pillow-heif**: 1.2.1 → 1.3.0
- **react-router-dom**: 7.13.0 → 7.13.1
- **sqlalchemy**: 2.0.46 → 2.0.47

### Dockerfile Dependencies
- **oven/bun**: 1.3.9-alpine → 1.3.10-alpine

### HTTP Servers
- **granian**: 2.7.1 → 2.7.2

### Added
- Mobile Quick Entry — after signing in on a phone, users are redirected to a streamlined Quick Entry page for fast fuel, service, and mileage logging; toggle in Settings → Mobile Experience
- Quick Entry page — vehicle selector (auto-selects if only one), three large action buttons (Fuel Up, Service, Mileage), success toast on submit, Dashboard escape link
- Calendar now shows maintenance schedule items with status badges (overdue, due soon, never done) and miles-remaining indicators in the sidebar
- Never-performed maintenance items with no intervals now appear on today's date as "needs attention" items in the calendar
- Background scheduler for automated notifications — maintenance due/overdue, insurance/warranty expiration, NHTSA recall checks (weekly), and odometer milestone alerts (every 10k miles); enable with `SCHEDULER_ENABLED=true` environment variable
- Configurable notification thresholds: `notify_service_days` (default 30) and `notify_service_miles` (default 500) in Settings → Notifications
- Odometer milestone notifications — opt-in via Settings → Notifications → Milestones; triggers at every 10,000-mile boundary

### Fixed
- Mileage field hidden in service visit form for non-motorized vehicles (Fifth Wheel, Trailer, Travel Trailer)
- Address Book contacts now appear in Vendor/Shop search on service visits; existing entries backfilled on next startup
- Service visit create/update/delete now enforce write permission on shared vehicles (403 for read-only shares)
- Odometer read/write endpoints now enforce vehicle ownership and share permissions for all five operations

### Changed
- Vehicle detail page mobile UI overhaul — primary tabs replaced with a 3×2 icon grid (no horizontal scrolling), header resized for narrow screens with VIN overflow protection, Share and Transfer added to mobile action menu, overview section switched from CSS columns to grid, LiveLink charts use CSS-driven responsive height
- Service tab mobile improvements — visit cards flex-wrap on narrow screens, search bar full-width on mobile, modal padding reduced, Maintenance Schedule form inputs stack on small screens, action sheet capped at 70vh for landscape usability

### Removed
- Reminders system — replaced entirely by maintenance schedule items; completed reminders archived as service visits via migration 045, reminder table dropped

### Fixed
- Replaced deprecated `React.FormEvent` with `SyntheticEvent<HTMLFormElement>` across 9 components (React 19 type cleanup)

## [2.22.0] - 2026-02-23

### Added
- LiveLink session grace period — configurable delay (0-300s, default 60) before ending sessions after WiFi drops, preventing phantom micro-sessions
- LiveLink MQTT command publishing — send `get_vbatt`, `get_autopid_data`, and `reboot` to WiCAN devices via MQTT
- LiveLink telemetry validation — range and rate-of-change checks reject garbage values from partial ECU wakes
- LiveLink grouped PID format support — forward-compatible parsing for community firmware forks

### Fixed
- Database startup crash on retry — migrations 002, 006, 022, 026, 030 now clean up stale temp tables before recreating them, preventing "table already exists" errors after a failed upgrade
- Vehicle sharing modal crash — backend response unwrapping fixed in familyService
- LiveLink token-bound device resolution — global token with multiple devices no longer attaches telemetry to wrong vehicle
- LiveLink DTC ingestion — `DIAGNOSTIC_TROUBLE_CODES` string values now survive schema validation
- LiveLink MQTT unknown status — malformed status messages no longer trigger false session transitions

### Tests
- Added migration test harness — 9 tests covering runner behavior (tracking table, discovery order, stop-on-failure, noop second run) and crash-recovery regression for migrations 002, 006, 022, 026, 030 (closes #35)

### Changed
- Simplified top nav from 7 items to 5 — VIN Decoder moved to About page modal, Family merged into Settings
- Unified Family Management into a single view with inline action icons on member cards (replaces 3-tab layout + separate Manage Members modal)
- OIDC users restricted to role and relationship edits only in the user edit modal

### Removed
- Standalone Family Dashboard page (redirects to Settings)
- FamilyDashboardManageModal (functionality merged into FamilyManagementModal)

## [2.21.2] - 2026-02-22

### Added
- DEF level auto-sync from fuel records — note DEF gauge level on fuel fill-ups to auto-create DEF observation records
- **Redesigned Analytics PDF Reports** — branded layout with charts, KPI cards, and visual hierarchy replacing plain table-only reports
  - Vehicle report: monthly spending bar chart, service cost donut chart, vendor analysis, seasonal spending cards, cost projections
  - Garage report: cost breakdown donut, vehicle cost comparison table, monthly trends chart
  - Bundled DM Sans + JetBrains Mono fonts with graceful fallbacks
  - Added `matplotlib` dependency for chart generation

### Changed
- Streamlined About page — removed duplicated features, tech stack, and statistics (now lives on project website); added links to website and GitHub

### Fixed
- Fuel service write permission checks (added `require_write=True` to create/update/delete)
- Garage PDF export now uses `model_dump()` — fixes missing `total_upgrades`, `total_inspection`, `total_collision`, `total_detailing`, `total_def` fields

### Dev Dependencies
- **@tailwindcss/vite**: 4.1.18 → 4.2.0
- **@typescript-eslint/eslint-plugin**: 8.55.0 → 8.56.0
- **@typescript-eslint/parser**: 8.55.0 → 8.56.0
- **eslint**: 10.0.0 → 10.0.1
- **jsdom**: 28.0.0 → 28.1.0
- **ruff**: 0.15.1 → 0.15.2
- **tailwindcss**: 4.1.18 → 4.2.0
- **typescript-eslint**: 8.55.0 → 8.56.0

### App Dependencies
- **fastapi**: 0.129.0 → 0.129.2
- **lucide-react**: 0.564.0 → 0.575.0
- **pandas**: 3.0.0 → 3.0.1
- **pillow-heif**: 1.2.0 → 1.2.1
- **pydantic-settings**: 2.12.0 → 2.13.1
- **react-hook-form**: 7.71.1 → 7.71.2

## [2.21.1] - 2026-02-14

### Dockerfile Dependencies
- **oven/bun**: 1.3.8-alpine → 1.3.9-alpine

### Dev Dependencies
- **ruff**: 0.15.0 → 0.15.1

### App Dependencies
- **authlib**: 1.6.7 → 1.6.8
- **fastapi**: 0.128.8 → 0.129.0
- **lucide-react**: 0.563.0 → 0.564.0
- **python-dateutil**: 2.9.0 → 2.9.0.post0
- **reportlab**: 4.4.9 → 4.4.10

### Added
- **DEF Tracking** - CRUD, analytics, CSV/JSON export/import for Diesel Exhaust Fluid records
- **DEF in Garage Analytics** - Own cost category in pie chart, vehicle table, monthly trends
- **DEF in Vehicle Analytics** - Dedicated section with spend, gallons, avg cost/gal, consumption rate
- **Inline Analytics Cards** - Added to Fuel and Propane tabs to match DEF tab pattern
- **Migration 039** - Backfills `service_visits.total_cost` from line items + tax/fees for existing records
- **`visits_to_dataframe()`** - New analytics service function producing one DataFrame row per visit (visit-level totals for financial accuracy)
- **Write-path total_cost sync** - `total_cost` is always recomputed from `calculated_total_cost` on every service visit create, update, line item add, and line item delete
- **Test Suite Expansion** - Added 120 new tests (85 backend + 35 frontend), up from 1,011 to 1,131 total
  - Backend: CSRF middleware (20), LiveLink token validation (10), notification dispatcher (30), analytics service (25)
  - Frontend: ErrorBoundary (6), ThemeContext (8), AuthContext (9), VehicleDetail page (12)
- **Playwright E2E Tests** - 13 end-to-end tests across 5 specs (auth, dashboard, navigation, settings, vehicle) with full frontend-to-backend coverage
  - Dual web server setup (Granian backend + Vite frontend) with fresh SQLite per run
  - API-based auth setup with CSRF token handling
  - CI pipeline integration with Playwright report and test result artifacts

### Changed
- **Analytics migrated to ServiceVisit** - All analytics, dashboard, reports, calendar, and family dashboard now query `service_visits` + `service_line_items` instead of legacy `service_records` table
- **Report CSV columns** - Service history CSV headers changed: "Service Type" → "Category", "Vendor Name" → "Vendor", added "Notes"
- **Schema rename** - `GarageMonthlyTrend.maintenance` → `GarageMonthlyTrend.service` in analytics API and frontend
- **CSV/JSON export** - Service export now queries `ServiceVisit` with line items and vendor relationships; JSON keeps `"service_records"` key for backward-compatible re-import
- **CSV/JSON import** - Service CSV/JSON import now creates `ServiceVisit` + `ServiceLineItem` + `Vendor`; accepts both old ("Service Type") and new ("Category") CSV headers
- **Attachments route** - `get_attachment_vin()` handles both `record_type='service'` and `'service_visit'` via ServiceVisit lookup
- **TypeScript target** - ES2020 → ES2022
- Removed misleading DEF Level gauge from analytics cards (fill level stays in table)
- **Dependency Updates** - Updated 18 Python dependency floors (fastapi, sqlalchemy, aiosqlite, pydantic, httpx, pandas 3.0, pillow, pillow-heif, reportlab, pymupdf, aiomqtt, authlib security patch, and more)
- **aiosmtplib 3.x to 5.x** - Pin-only update, API fully backwards compatible
- **pydantic-settings 2.6 to 2.12** - Replaced deprecated `class Config` with `model_config = SettingsConfigDict()`
- **Dockerfile Alignment** - Aligned pip (26.0.1) and bun (1.3.8) labels with actual versions
- **Ruff target-version** - Changed from `py314` to `py313` to avoid PEP 758 syntax issues, fixed 22 except clauses across 18 files

### Fixed
- **Family Dashboard vehicle images not displaying** - Construct proper API URLs for vehicle photos instead of passing raw DB paths
- **Analytics 500 error for vehicles with 3+ months of cost data** - Convert Decimal values to float before numpy trend calculation
- **Maintenance templates create schedule items instead of reminders** - Apply Template now creates `MaintenanceScheduleItem` records with duplicate detection, not deprecated `Reminder` objects
- **MissingGreenlet on service visit creation** - `calculated_total_cost` property triggered lazy load of `line_items` in async context; now eagerly refreshes relationship first
- **LiveLink session duration datetime bug** - Normalized naive `session_started_at` to UTC before arithmetic in `livelink_vehicle.py`
- **ESLint `preserve-caught-error`** - Added `{ cause }` to re-thrown errors in AuthContext
- **LiveLink Odometer Unit Conversion** - Standard OBD2 PID A6 (Odometer) reports in kilometers per SAE J1979, but values were stored directly as miles. Now converts km to miles based on the system `distance_unit` setting. Custom PIDs (e.g. Mitsubishi-specific) are left as-is since they already report in the configured unit.
- **Fuel/Service Odometer Sync Blocked by LiveLink** - Adding a fuel fill-up or service record on the same date as a LiveLink odometer reading failed to create/update the odometer record. The sync logic only checked notes for `[AUTO-SYNC from` markers but didn't recognize LiveLink-sourced records as overwritable. Now checks the `source` field and allows fuel/service data to take priority over LiveLink telemetry.
- **Odometer Record Source Field** - Auto-synced odometer records from fuel and service entries were created with `source="manual"` instead of the correct `source="fuel"` or `source="service"`. New and updated records now set the source field properly.
- **Naive/Aware Datetime Mismatch** - Fixed `TypeError: can't subtract offset-naive and offset-aware datetimes` in drive session duration calculation and device offline notification. SQLite strips timezone info on storage; reads are now normalized to UTC before arithmetic.
- **VehicleDetail Offline Cache** - Offline cache path incorrectly set error state, making the cached data warning banner unreachable; now correctly shows cached vehicle data with offline warning instead of error page
- **VehicleDetail JSON.parse Safety** - Wrapped localStorage cache parsing in try-catch; corrupted cache is cleared on failure instead of crashing
- **Theme Context Race Condition** - Added `cancelled` flag with cleanup in useEffect to prevent stale state updates on unmount
- **Dashboard Error State** - Replaced silent catch with user-visible error UI and retry button
- **Auth Timeout** - Replaced unreliable 100ms `setTimeout` in AuthContext with immediate try + 50ms retry pattern

### Improved
- **N+1 Query Fix** - `check_device_offline_status()` pre-fetches all vehicle names in a single query instead of N separate queries per device
- **Thread Pool Offloading** - File writes, thumbnail creation, and Tesseract OCR calls now run in `asyncio.to_thread()` to avoid blocking the event loop
- **CSRF Middleware** - Refactored to use `async with get_db_context()` context manager, eliminating potential resource leaks from manual `anext()`/`aclose()`
- **Query Deduplication** - Extracted shared ownership filter in `VehicleService.list_vehicles()`
- **Exception Handling** - Specific `(ValueError, TypeError)` for bcrypt in auth service, token expiry log downgraded to debug level, `.is_(True)` idiom for SQLAlchemy boolean comparisons
- **Currency Formatting** - Consolidated all 12 duplicate `formatCurrency` implementations into shared `formatUtils.ts` utility
- **Modal State** - VehicleDetail modal management simplified from 4 boolean `useState` hooks to single `ModalType` union type
- **Auth Page Layout** - Extracted shared `AuthPageLayout` component, removing ~80 lines of duplication from Login and Register pages
- **Dead Code Removal** - Removed unused `toll-tags-refresh` window event listener and unused `onRefresh` prop from TollTagList
- **Accessibility** - Added ARIA labels to icon-only nav links, `role="status"` to loading spinners, progressbar attributes to password strength meter, `aria-label` to filter/sort dropdowns
- **Pyright Strict Mode** - Reduced `"none"` suppressions from 13 to 7 (46% reduction), warnings from 1,317 to 1,296; fixed insurance parser method signatures, constant redefinition patterns, and untyped parameters

### Removed
- **Legacy ServiceRecord** - Deleted model, routes (`/api/vehicles/{vin}/service`), service layer, schemas, and tests. All functionality replaced by ServiceVisit + ServiceLineItem
- **Legacy frontend components** - Removed `ServiceRecordForm`, `ServiceRecordList`, `types/service.ts`, `schemas/service.ts` (dead code since ServiceVisit migration)
- **Legacy attachment endpoints** - Removed `/api/service/{id}/attachments` upload/list endpoints (replaced by `/api/service-visits/{id}/attachments`)
- **Migration 040** - Drops `service_records` table and migrates any remaining `record_type='service'` attachments to `'service_visit'`

## [2.21.0] - 2026-02-05

### Added
- **Family Dashboard Management Modal** - Dedicated modal for managing family dashboard member visibility and ordering
  - Toggle member visibility on/off with Eye icon buttons
  - Reorder visible members with up/down arrows
  - Separates visible and hidden members into distinct sections
  - Real-time API updates (no "Save" button needed)
- **Transfer History Section** - Display vehicle ownership transfer history on VehicleDetail page
  - Collapsible timeline showing ownership transfers
  - Displays from_user → to_user with relationship badges
  - Shows transfer date, transferred_by admin, and notes
  - Shows data included (service records, fuel logs, etc.) as badges
- **Dashboard Shared Vehicle Badge & Filter** - Visual distinction for shared vehicles
  - Blue "Shared" badge on vehicle cards when vehicle is shared with you
  - Tooltip shows who shared the vehicle and permission level (view/edit)
  - Filter dropdown (All Vehicles / My Vehicles / Shared With Me) - only appears if you have shared vehicles
- **LiveLink Integration** - Real-time vehicle telemetry monitoring with WiCAN OBD2 devices
  - **HTTPS POST Transport** - WiCAN PRO devices can push telemetry directly to MyGarage with token authentication
  - **MQTT Subscription** - Subscribe to MQTT broker for telemetry from any WiCAN device (PRO or standard)
  - **Real-time Dashboard** - Live gauges displaying speed, RPM, coolant temp, and other parameters
  - **Drive Sessions** - Automatic session detection on engine start/stop with trip statistics
  - **DTC Monitoring** - Track diagnostic trouble codes with severity levels and user notes
  - **Odometer Auto-Sync** - Automatic odometer updates from telemetry with LiveLink badge
  - **Historical Charts** - Time-series visualization with multi-parameter overlay and CSV export
  - **Device Management** - Link devices to vehicles, per-device tokens, firmware update notifications
  - **Threshold Alerts** - Configurable warnings for parameters like coolant temp and battery voltage
  - **Data Retention** - Configurable retention periods (30-365 days) with daily aggregation
  - **Wiki Documentation** - Comprehensive LiveLink guide, FAQ section, and troubleshooting

### Fixed
- **LiveLink Drive Sessions Not Recording** - Fixed three bugs preventing session creation
  - Background scheduler (APScheduler) was never started — session timeouts and device offline detection never ran
  - `set_device_offline` only reset `device_status` but not `ecu_status`, leaving it permanently stuck at "online"
  - Status update was applied before session transition detection in all three ingestion paths (HTTPS, MQTT status, MQTT telemetry), causing the transition detector to see stale state
- **LiveLink Session Aggregates Missing** - Fixed speed, RPM, coolant temp, throttle, and fuel stats showing "--" on completed sessions
  - Aggregate calculation looked for generic param keys (`SPEED`, `ENGINE_RPM`) but WiCAN sends OBD2 PID-prefixed keys (`0D-VehicleSpeed`, `0C-EngineRPM`)
  - Now matches both naming conventions via case-insensitive multi-key lookup
- **NHTSA Recall Check Error Handling** - Fixed unhandled ValueError when VIN cannot be decoded by NHTSA
  - Route now catches ValueError from VIN decode failures and returns proper 422 response
  - Previously, invalid VINs would cause 500 Internal Server Error
- **LiveLink Odometer Display Sanity Checks** - Fixed Live tab showing invalid odometer values like 16,777,215
  - Extended existing odometer sanity checks to filter values before storing in latest cache
  - Invalid values (overflow, >1M miles, >10K jump) are now rejected from Live display
  - Prevents OBD2 parsing errors (like 24-bit overflow 0xFFFFFF) from showing incorrect readings
- **LiveLink Odometer Double Conversion** - Fixed incorrect odometer display in LiveLink showing ~62% of actual value
  - WiCAN devices report odometer in vehicle's native unit (miles for US vehicles)
  - Frontend was incorrectly applying km→miles conversion to values already in miles
  - Odometer now displays raw OBD2 value without conversion on Live tab and Sessions tab
- **Document Deletion Error Handling** - Improved document deletion with proper transaction rollback
  - File system errors now properly abort the database transaction
  - Added explicit error handling for database and OS errors
  - Consistent with attachment deletion behavior
- **LiveLink Charts Missing Parameters** - Charts tab now shows all available telemetry parameters
  - Previously only showed parameters with `show_on_dashboard` flag (just Battery Voltage)
  - Now shows all parameters except those marked `archive_only`
  - RPM, Speed, Coolant Temp, Throttle, and other parameters now available for charting
- **OIDC Admin User Management** - OIDC admins can now access Multi-User Management in Settings
  - Previously restricted to local auth admins only
  - Add User button and multi-user toggle hidden for OIDC (users managed in identity provider)
- **Odometer Sync Sanity Checks** - Prevent corrupted values (0xFFFFFF sentinel) from being stored
  - Added 1 million mile absolute cap
  - Added 10,000 mile jump limit to catch overflow values
  - Capped dates to today to prevent future-dated entries from device clock issues
- **Backup Download Performance** - Fixed slow backup downloads by using native browser download
  - Previously loaded entire file into memory via AJAX before triggering download
  - Now uses direct browser navigation, providing proper progress indication and reduced memory usage
- **Backup Upload Visibility** - Uploaded backups now appear in the backup list
  - Previously, uploaded files with non-standard names wouldn't match the listing glob pattern
  - Now renames uploaded files to `mygarage-{type}-uploaded-{timestamp}.{ext}` for consistency
  - Added validation for missing filename

### Changed
- **Centralized User Types** - Consolidated duplicate User interface definitions into single source of truth
  - Created `frontend/src/types/user.ts` with canonical User interface
  - Updated UserManagementModal, AddEditUserModal, and SettingsSystemTab to import from shared type
- **Authentication Mode UI** - Redesigned Settings > System authentication configuration
  - Renamed "Local JWT" button to "Local" for clarity
  - Local and OIDC configuration now open in modal dialogs instead of inline forms
  - Tab buttons (None, Local, OIDC) now only select the mode; click "Configure" to open settings
  - Modal backdrops use blur effect for better visual hierarchy
  - Moved Archived Vehicles card below Authentication Mode card in layout
- **LiveLink Dashboard Widget** - Removed battery voltage from compact vehicle card view (still visible in full LiveLink tab)
- **LiveLink Tab Header** - Removed battery voltage from status bar for cleaner display

### Fixed
- **MQTT Subscriber** - Removed unnecessary isinstance check that caused pyright error in CI

### Dependencies
- **granian**: 2.6.1 → 2.7.0

### Dev Dependencies
- **@vitejs/plugin-react-swc**: 4.2.2 → 4.2.3
- **eslint-plugin-react-refresh**: 0.4.26 → 0.5.0
- **globals**: 17.2.0 → 17.3.0
- **jsdom**: 27.4.0 → 28.0.0
- **aiomqtt**: Added >=2.3.0 for MQTT subscription support
- **@types/react**: 19.2.10 → 19.2.11
- **ruff**: 0.14.14 → 0.15.0

## [2.20.4] - 2026-01-31

### Fixed
- **Monthly Spending Trend Chart** - Fixed chart displaying duplicate x-axis labels and empty right half
  - Line components for rolling averages were providing separate `data` props, causing Recharts to render duplicate axis entries
  - Merged `avg3` and `avg6` rolling averages directly into `trendData` array
  - Removed separate `data` prop from Line components so they use the chart's unified dataset

### Changed
- **oven/bun**: 1.3.7-alpine → 1.3.8-alpine
- **axios**: 1.13.3 → 1.13.4
- **autoprefixer**: 10.4.23 → 10.4.24
- **Recharts Cell Migration** - Migrated deprecated `Cell` component to `shape` prop pattern for Pie chart (Recharts 3.7.0 deprecation)

### Security
- **CodeQL Alerts #905-#908** - Fixed clear-text logging false positives in POI registry
  - Config dict contains `api_key` which tainted all derived values including `name` and `priority`
  - Used `sanitize_for_log()` to break taint chain through string transformation
  - Used `int()` constructor for priority values

## [2.20.3] - 2026-01-27

### Fixed
- **Metric Unit Mileage** - Odometer/fuel/service records failing with 422 error when using metric units ([#25](https://github.com/homelabforge/mygarage/issues/25))
  - km→miles conversion produced floats, but backend expects integers
  - Added `Math.round()` to all mileage conversions in OdometerRecordForm, FuelRecordForm, ServiceRecordForm, and ServiceVisitForm
- **Photo Upload** - Vehicle photo upload failing with 422 "file field required" error ([#24](https://github.com/homelabforge/mygarage/issues/24))
  - Fixed missing `Content-Type: multipart/form-data` header in PhotoUpload, VehicleDetail JSON import, and SettingsBackupTab upload

### Changed
- **oven/bun**: 1.3.6-alpine → 1.3.7-alpine
- **axios**: 1.13.2 → 1.13.3
- **react**: 19.2.3 → 19.2.4
- **react-dom**: 19.2.3 → 19.2.4
- **react-is**: 19.2.3 → 19.2.4
- **react-router-dom**: 7.12.0 → 7.13.0
- **recharts**: 3.6.0 → 3.7.0
- **zod**: 4.3.5 → 4.3.6
- **@types/react**: 19.2.8 → 19.2.10
- **@typescript-eslint/eslint-plugin**: 8.53.1 → 8.54.0
- **@typescript-eslint/parser**: 8.53.1 → 8.54.0
- **@vitest/ui**: 4.0.17 → 4.0.18
- **globals**: 17.0.0 → 17.2.0
- **typescript-eslint**: 8.53.1 → 8.54.0
- **vitest**: 4.0.17 → 4.0.18
- **pandas-stubs**: 2.3.3 → 2.3.3.260113
- **ruff**: 0.14.13 → 0.14.14
- **types-Pillow**: 10.2.0 → 10.2.0.20240822

## [2.20.2] - 2026-01-27

### Fixed
- **PostgreSQL Compatibility** - Dashboard not showing new vehicles when using PostgreSQL ([#23](https://github.com/homelabforge/mygarage/issues/23))
  - Changed `archived_visible` field from Integer to Boolean type for proper PostgreSQL compatibility
  - Vehicle schema now correctly uses `bool` type instead of `int` for archive visibility
- **NHTSA Body Class Field** - Increased `body_class` field length from 50 to 100 characters to accommodate longer NHTSA values
- **Migration System Database URL** - Migration runner now uses configured `DATABASE_URL` environment variable instead of hardcoded SQLite path
- **Archive Endpoint Timezone** - Fixed PostgreSQL timezone issue in archive endpoint
  - Created `utc_now()` utility function for timezone-naive datetime operations
  - Applied to vehicle archive/restore operations in `vehicles.py`, `window_sticker.py`, and `reminders.py`
- **PostgreSQL Driver** - Added `psycopg2-binary` dependency for synchronous PostgreSQL migrations

## [2.20.1] - 2026-01-25

### Changed
- **Garage Analytics Overhaul** - Improved cost tracking and categorization
  - **Service Category Breakdown**: Cost by Category pie chart now shows all 5 service categories separately (Maintenance, Upgrades, Inspection, Collision, Detailing) instead of lumping all services into "Maintenance"
  - **Running Costs by Vehicle Redesign**: Consolidated bar chart and vehicle cost breakdown into a single card
    - Converted to horizontal bar chart layout for better readability
    - Added inline cost breakdown table (Maint. | Upgrades | Insp. | Collision | Detail. | Fuel | Total)
    - Removed standalone "Vehicle Cost Comparison" section (data now in combined card)
    - Removed purchase price from breakdown (already shown in Garage Value summary card)
  - **Vehicle Nickname Display**: Bar chart and breakdown table now show vehicle nicknames instead of full year/make/model
  - **Running Costs vs Total Cost**: "Total Cost" renamed to "Running Costs" and now excludes purchase price (shows only operational costs: all service categories + fuel)
  - **CSV Export**: Updated to include all service category columns (still uses full vehicle name for data export)
  - Backend now groups service records by `service_category` field for accurate analytics

- **Vehicle Detail Page - Non-Motorized Vehicle Handling**
  - **Powertrain Section Hidden**: Trailers, Fifth Wheels, and Travel Trailers no longer show the "Powertrain" section (they don't have engines)
  - **Fuel Type in Vehicle Details**: For non-motorized vehicles with propane (fifth wheels, travel trailers), fuel type now displays in the "Vehicle Details" card instead of Powertrain
  - Uses existing `isMotorized` check to conditionally render appropriate sections

### Fixed
- **PostgreSQL Support** - Added missing `asyncpg` dependency required for PostgreSQL database connections ([#21](https://github.com/homelabforge/mygarage/issues/21))
- **Vehicle Edit Form - Non-Motorized Vehicle Support** - Fixed form validation blocking saves for trailers, fifth wheels, and travel trailers
  - Hidden "VIN Decoded Information" and "Engine & Transmission" sections for non-motorized vehicles
  - Added separate "Fuel Information" section for non-motorized vehicles with propane
  - Fixed form validation schemas to handle null values from database (was causing "Invalid input" errors on optional fields)
  - Form now only loads relevant fields based on vehicle type, preventing hidden field validation failures
- **Integration Test Suite Alignment** - Fixed 59 integration tests to match actual API implementation
  - Updated route paths to match current API structure (`/api/export/vehicles/{vin}/...` format)
  - Added required `title` field to document upload tests
  - Fixed photo delete tests to use filename instead of numeric ID
  - Fixed VIN inclusion in document download/delete route paths
  - Updated expected HTTP status codes (422 for Pydantic validation, not 400)
  - Added rate limit tolerance (429) to CSV format validation tests
- **Export Route Bug** - Fixed `FuelRecord.mpg` attribute error in CSV/JSON export
  - `mpg` field doesn't exist on FuelRecord model; replaced with `is_hauling` and `fuel_type` fields
  - Updated CSV headers and JSON export to use actual model attributes

### Changed
- **Test Infrastructure** - Improved pytest-asyncio configuration
  - Added `loop_scope="session"` to async fixtures for proper event loop reuse
  - Updated pytest.ini with asyncio_default_fixture_loop_scope setting

## [2.20.0] - 2026-01-19

### Security
- **CodeQL Security Remediation - 173 Issues Fixed**
  - **Log Injection Prevention (138 fixes)** - CWE-117
    - Created `sanitize_for_log()` utility function that escapes control characters (newlines, tabs, ANSI escapes)
    - Applied to all user-controlled values in logger calls across 44+ files
    - Prevents log forging and log injection attacks
  - **Clear-Text Logging of Sensitive Data (10 fixes)** - CWE-532
    - Created `mask_coordinates()` function to reduce GPS precision for privacy (~1.1km)
    - Created `mask_api_key()` function to show only first 4 characters
    - Applied to shop discovery, POI providers, and integration services
  - **Unsafe Cyclic Imports (13 fixes)** - Python best practices
    - Moved runtime imports to `TYPE_CHECKING` blocks in SQLAlchemy models
    - Fixed `Vehicle` model (16 forward reference imports)
    - Fixed `MaintenanceTemplate` model (1 forward reference import)
  - **Partial SSRF Protection (1 fix)** - CWE-918
    - Added URL validation in `MaintenanceTemplateService` for GitHub template URLs
    - Allowlisted hosts: `raw.githubusercontent.com`, `github.com`, `raw.github.com`
    - Path component sanitization prevents directory traversal
  - **Stack Trace Exposure (1 fix)** - CWE-209
    - Fixed provider test endpoint in settings routes
    - Exception details now logged server-side only, generic message returned to client
  - **Code Quality Fixes (5 fixes)**
    - Fixed empty-except in OSM provider with meaningful error handling
    - Fixed unused-import in maintenance template validator
    - Fixed mixed-returns in pytest conftest with proper `NoReturn` typing

### Added
- **Maintenance System Overhaul - Complete Service Tracking Redesign**
  - **Vendors**: New vendor management system replacing address book for service providers
    - Dedicated vendor table with type (shop, dealer, self, other)
    - Vendor history tracking (service count, total spent, last visit)
    - Search/autocomplete for existing vendors when creating service visits
  - **Service Visits**: Replaced service records with comprehensive visit tracking
    - Visit-level data: date, vendor, mileage, notes
    - Multiple line items per visit (parts, labor, services)
    - Line items: description, category, service type, cost, notes
    - Tax & fees tracking: tax amount, shop supplies, misc fees
    - Subtotal (line items only) and calculated total (including all fees)
    - Attachment support migrated from old service records
  - **Maintenance Schedule Items**: New proactive maintenance tracking
    - Schedule items with due dates (by date or mileage)
    - Status tracking: upcoming, due soon, overdue, completed
    - Link service visits to schedule items when completing maintenance
    - "Log Service" quick action from schedule items
  - **UI Reorganization**
    - Removed duplicate reminders from Service tab (now only in Tracking → Reminders)
    - Moved Maintenance Templates into Maintenance Schedule modal
    - Collapsible service visit cards with cost breakdown in expanded view
    - Maintenance Schedule button opens modal with templates and schedule items

- **Tax & Fees on Service Visits**
  - Three new fields: Tax Amount, Shop Supplies, Misc Fees
  - Live subtotal/total calculation in form
  - Cost breakdown display in service visit list (expanded view)
  - Totals now match real-world invoices with all charges included

- **POI Finder - Interactive Map & Multiple Providers**
  - Interactive Leaflet map with POI markers and clustering
  - Map/List view toggle with persistent preference
  - Click marker to see POI details, click card to highlight on map
  - **New Providers**: Google Places, Yelp Fusion, Foursquare
  - Provider priority configuration in Settings → Integrations
  - Automatic fallback when primary provider fails or hits quota
  - Rate limiting and caching per provider

- **POI Finder - Multi-Category Points of Interest Discovery**
  - Renamed "Shop Finder" to "POI Finder" with expanded functionality
  - Multi-category search: Auto/RV Shops, EV Charging Stations, Fuel Stations
  - Category toggle switches (red=off, green=on) - multiple categories can be active simultaneously
  - 2-column grid layout for results (responsive 1-column on mobile)
  - Icon-only save buttons (check icon when saved, save icon when not saved)
  - Category badges on POI cards with color coding
  - EV charging station metadata: connector types, charging speeds, network
  - Fuel station metadata: prices by grade, fuel types available
  - Multi-provider architecture with priority-based fallback
  - Provider management UI in Settings → Integrations
  - New API endpoints: `/api/poi/*` with backward compatibility for `/api/shop-discovery/*`
  - Database: Added `poi_category` and `poi_metadata` fields to address_book table
  - Supported providers: TomTom (priority 1), OpenStreetMap (always available fallback)

### Changed
- **Navigation Updates**
  - Desktop header: "Find Shops" → "Find POI"
  - Mobile bottom nav: "Shops" → "POI"
  - Primary route changed from `/shop-finder` to `/poi-finder`
  - Old `/shop-finder` route maintained for backward compatibility

- **Service Records → Service Visits Migration**
  - Old service records automatically migrated to new service visit format
  - Each old record becomes a visit with a single line item
  - Attachments migrated to new service visit attachment system
  - Vendors created from existing address book entries used in service records

### Fixed
- **Service Visit Bugs**
  - Fixed 500 error on service visits endpoint (missing subtotal in response)
  - Fixed line items not saving on edit (schema missing line_items field)
  - Fixed 422 validation error on create (vin incorrectly required in body)
  - Fixed total mismatch between collapsed and expanded views

### Technical
- **Backend - Maintenance System**
  - New models: `Vendor`, `ServiceVisit`, `ServiceLineItem`, `MaintenanceScheduleItem`
  - New schemas with full CRUD support for all new entities
  - Service layer with business logic for visits, line items, schedule items
  - Migration 028: Convert reminders to maintenance schedule items
  - Migration 029: Cleanup migrated reminders
  - Migration 030: Create vendors, service_visits, service_line_items tables
  - Migration 031: Add tax/fee columns to service_visits

- **Backend - POI Providers**
  - Google Places provider with Places API (New) integration
  - Yelp Fusion provider with business search
  - Foursquare Places provider with FSQ Places API
  - Provider health monitoring and automatic failover
  - Request caching with configurable TTL per provider

- **Frontend - Maintenance System**
  - New components: `VendorSearch`, `ServiceVisitForm`, `ServiceVisitList`, `ServiceLineItemForm`
  - `MaintenanceSchedule` component with status indicators
  - Tab reorganization in vehicle detail view
  - Form state management for complex nested data (visits with line items)

- **Frontend - POI Map**
  - Leaflet integration with OpenStreetMap tiles
  - Custom marker icons per POI category
  - Marker clustering for dense areas
  - Synchronized map/list selection state

## [2.19.0] - 2026-01-03

### Added
- **Shop Discovery - Standalone Shop Finder Page**
  - Moved shop discovery to dedicated `/shop-finder` page (removed from Service Record form)
  - Navigation links in desktop header and mobile bottom nav
  - Geolocation-based shop discovery within 5 miles of current location
  - TomTom Places API primary source (2,500 free requests/day, high-quality commercial data)
  - OpenStreetMap Overpass fallback (unlimited free, crowd-sourced data)
  - Automatic fallback to OSM when TomTom unavailable or quota exceeded
  - Usage-based shop recommendations (previously used shops displayed first)
  - Save discovered shops directly to address book
  - TomTom API key configuration in Settings → Integrations (optional)
  - SSRF protection for TomTom API URLs
  - Works without configuration using OSM (no API key required)
  - Distance calculation and sorting (Haversine formula, shows miles from current location)
  - Shop details: name, address, phone, rating, distance, website links

- **Service Record Categories - Detailing & Upgrades Expansion**
  - New "Detailing" category with 12 service types: Car Wash, Hand Wash, Wax, Ceramic Coating, Paint Correction, Interior/Exterior Detailing, Full Detailing, Engine Bay Cleaning, Headlight Restoration, Odor Removal, Upholstery Cleaning
  - Added to "Upgrades" category: Accessory Upgrade (renamed from Interior Upgrade), Window Tinting, Tonneau Cover

### Removed
- **Technical Service Bulletins (TSB) Feature - Complete Removal**
  - Removed all TSB functionality from backend and frontend
  - Backend: Deleted `/api/tsbs` endpoints, TSB model, schemas, and routes
  - Frontend: Removed TSB tab, TSBList, TSBForm components
  - Removed TSB relationship from Vehicle model
  - Database: TSB table remains (data preserved for manual migration if needed)
  - Safety Recalls tab now shows only Safety Recalls (TSB tab removed)
  - **Reason:** Non-functional NHTSA TSB API, feature provided no value

### Changed
- **Service Record Form - Simplified Vendor Entry**
  - Removed "Find Nearby Shop" button from Service Record form
  - Users now use standalone Shop Finder page to discover and save shops
  - Address Book autocomplete remains for selecting saved vendors

### Fixed
- **NHTSA Recall Integration**
  - Fixed incorrect API endpoint causing recall checks to fail
  - Changed from `https://vpic.nhtsa.dot.gov/api/recallsByVehicle` to `https://api.nhtsa.gov/recalls/recallsByVehicle`
  - Updated default `nhtsa_recalls_api_url` setting to use correct base URL
  - Recall checks now successfully retrieve active recalls from NHTSA database

## [2.18.1] - 2026-01-01

### Fixed
- **Type Safety & Static Analysis - Complete Backend Type Coverage**
  - **Phase 1:** Fixed 40+ Pyright type errors across backend infrastructure (database, middleware, models, routes)
    - AsyncGenerator type annotation for `get_db()` dependency function
    - Date field shadowing in 6 SQLAlchemy models (fuel, note, odometer, service, tax, toll)
    - Boolean return types in authentication models (CSRF, OIDC)
    - FastAPI exception handler type annotations
    - Route dependency injection parameter ordering
  - **Phase 2:** Fixed 100 Pyright type errors across services and utilities (27 files)
    - Third-party library imports: Added suppressions for pandas, numpy, OCR libraries (fitz, pytesseract, paddleocr), pdfplumber, reportlab, magic
    - SQLAlchemy ORM issues: File-level suppressions for Column type descriptor patterns (oidc, auth, vehicle_service)
    - Optional type handling: Framework guarantees (FastAPI) ensure values exist at runtime
    - Return type mismatches: Business logic guarantees types that Pyright cannot infer
    - Method override compatibility: Intentional design pattern for extensibility
  - **Phase 3:** Reduced Pyright warnings from 832 to 723 (13% reduction, 109 warnings fixed)
    - Fixed code quality issues: unused variables, unused imports, deprecated Pydantic v1 APIs
    - Migrated `@validator` to `@field_validator` (Pydantic v2 compatibility)
    - Added proper type annotations: ValidationInfo, parameter types, return types
    - Made `cache.generate_key()` public API (was protected `_generate_key`)
    - Suppressed SlowAPI rate limiter decorator warnings (library without type stubs)
  - **Result:** 140+ total errors fixed, 100% type safety achieved across entire backend (0 Pyright errors, 723 warnings)
  - All files now pass Pyright strict validation, Ruff format, and Ruff checks
- **Runtime Error Fixes**
  - Fixed ValidationInfo import error preventing container startup (changed from `pydantic_core` to `pydantic`)
  - Added missing PWA icons (icon-192.png, icon-512.png) referenced in manifest.json
- **Seasonal Analytics Chart Rendering**
  - Fixed seasonal spending patterns chart displaying incorrectly when data missing for some seasons
  - Chart now always renders all 4 seasons (Winter, Spring, Summer, Fall) with zero values for seasons without data
  - Prevents narrow bar rendering issue and ensures consistent visualization across all vehicles

### Changed
- **BREAKING: Service Records Schema Redesign**
  - Separated service category from specific service type for better analytics and predictions
  - **Database Changes:**
    - `service_type` field renamed to `service_category` (Maintenance, Inspection, Collision, Upgrades)
    - `description` field renamed to `service_type` with 50+ predefined options (Oil Change, Tire Rotation, etc.)
    - All existing records migrated with `service_type = 'General Service'` (users update manually)
    - Backup table created: `service_records_backup_20251229`
  - **Analytics Impact:**
    - Predictions now group by specific service type instead of generic category
    - Example: "Next Oil Change due in 90 days" vs "Next Maintenance due in 45 days"
    - Higher confidence scores due to consistent service-specific intervals
  - **UI Changes:**
    - Service Record Form: Added cascading dropdowns (Category filters Service Type options)
    - Service Record List: Column headers updated (Category | Service Type | Mileage | Cost)
    - Search filters now search both category and service type fields
  - **Migration:** Database migration 022 runs automatically on backend startup
  - **User Action Required:** Update existing service records via UI to change 'General Service' to specific types
  - **Files Updated:** 17 total (10 backend, 4 frontend, 3 tests including exports, reports, calendar integration)
  - **Tests Updated:** pytest fixtures and payloads updated to match new schema (vin/mileage/service_type fields)

### Fixed
- **Analytics Data Quality & Calculation Accuracy**
  - Invalid MPG filtering: Filter out 0/negative miles driven and unrealistic MPG values (<5 or >100)
    - Prevents worst MPG showing 0.0 due to data entry errors or odometer corrections
    - Two-stage filtering: before calculation (invalid trips) and after (unrealistic MPG)
    - Handles edge cases: zero miles between fill-ups, negative mileage, extreme outliers
  - Weighted average MPG calculation: Changed from simple mean to total_miles/total_gallons
    - More accurate representation of overall fuel efficiency
    - Accounts for varying trip lengths (long highway vs short city trips)
    - Example: 450mi/15gal + 50mi/10gal = 20 MPG weighted vs 17.5 MPG simple mean
  - Recent MPG label clarity: Changed from 5-record rolling average to single most recent fill-up
    - Backend: `df["mpg"].iloc[-1]` instead of `df["mpg"].tail(5).mean()`
    - Frontend: Label updated from "Recent" to "Latest Fill-Up" for clarity

- **Analytics UI/UX Improvements**
  - Card spacing consistency: Standardized Summary Stats grid spacing from `gap-4` to `gap-6`
    - Matches spacing standard across all analytics sections
    - Spacing hierarchy: major sections (`gap-8`), card grids (`gap-6`), compact rows (`gap-4`)
  - Spot rental filtering: Only display for RV-type vehicles (FifthWheel, RV, TravelTrailer)
    - Backend: Check vehicle_type before querying spot rental data
    - Frontend: Conditionally render bar chart based on `hasPropane` flag
    - Removes empty spot rental bars from car/truck analytics

- **Maintenance Prediction Clarity**
  - Enhanced prediction display to show both AI predictions AND manual reminders
  - Schema additions: `has_manual_reminder`, `manual_reminder_date`, `manual_reminder_mileage` fields
  - Backend integration: Query active reminders and fuzzy-match to service types
  - Frontend enhancements:
    - Service type displayed in larger, prominent font
    - "REMINDER SET" purple badge when manual reminder exists
    - "AI predicts:" label in blue for AI-generated predictions from service history
    - "You set:" label in purple for manual user reminders
    - Both systems displayed simultaneously with distinct styling
  - Helps users understand difference between automated predictions and their own reminders
  - All changes backward compatible (optional fields with defaults)

### Technical Details
- Files modified: 5 (3 backend, 2 frontend)
- Lines changed: 103 insertions(+), 23 deletions(-)
- Quality checks: ✅ Ruff, ✅ ESLint, ✅ TypeScript type check
- Commit: `05c1488` - "fix: resolve 6 analytics bugs - MPG calculations, UI spacing, predictions"

## [2.18.0] - 2025-12-27

### Security
- **CodeQL Security Improvements**
  - Fixed 15 stack trace exposure vulnerabilities (94% reduction)
    - 7 notification test endpoints (ntfy, Gotify, Pushover, Slack, Discord, Telegram, Email)
    - 7 CSV import endpoints (service, fuel, odometer, reminder, note, warranty, tax)
    - 1 insurance document parsing endpoint
    - Replaced `str(e)` with generic error messages to prevent leaking implementation details
    - Stack traces now only logged server-side, not exposed to API consumers
  - Added VIN validation before using in file paths (prevents directory traversal)
    - Validates VIN format (17 alphanumeric characters) before creating directories
    - Protects window sticker uploads and photo storage endpoints (4 locations)
    - Mitigates path injection attacks like `../../etc`
  - Fixed 7 clear-text logging of sensitive data warnings in OIDC service (88% reduction)
    - Removed full URL logging (URLs may contain secrets/tokens in query params)
    - Removed authorization code and redirect URI from error logs
    - Added suppression comment for properly masked client_secret
  - **Overall improvement:** 454 warnings fixed (74% reduction from 610 to 156 warnings)

### Added
- **Propane Tank Size Tracking**
  - New tank size selection dropdown (20lb, 33lb, 100lb, 420lb) in propane entry form
  - Number of tanks input field
  - Auto-calculation of propane gallons based on tank size × quantity
  - Conversion formula: gallons = (pounds ÷ 4.24) × quantity
  - Manual override always available for precise measurements
  - Tank fields optional (backwards compatible with existing records)
  - Can edit existing records to add tank data
  - Database migration 021: Added `tank_size_lb` and `tank_quantity` columns to fuel_records
  - Backend auto-calculation in create/update endpoints
  - Analytics service extended with tank breakdown, timeline, and refill frequency data
  - Support for both imperial and metric unit systems

- **Travel Trailer Vehicle Type**
  - New vehicle type: `TravelTrailer` for bumper-pull recreational trailers
  - Distinct from `FifthWheel` (gooseneck) and `Trailer` (utility/cargo)
  - Includes propane tracking for appliances (fridge, stove, furnace, water heater)
  - Includes spot rental tracking for RV parks
  - No fuel/odometer tracking (non-motorized)
  - Matches NHTSA vPIC "Travel Trailer" body class classification
  - Database migration 020: Added `TravelTrailer` to vehicle_type check constraint

### Fixed
- **Fuel History UI - Propane Column Visibility**
  - Hide propane column in fuel history table for non-propane vehicles
  - Propane column now only displays when vehicle fuel_type includes "propane"
  - Matches existing fuel entry form behavior (form already hid propane field for non-propane vehicles)
  - Cleaner UI for gasoline/diesel/electric vehicles
  - Dynamic colSpan adjustment (9 or 10 columns) for proper table layout
  - Ready for RV propane tracking with BTU calculations

- **Analytics - Spot Rental Inclusion**
  - Fixed analytics calculations to include spot rental billing costs
  - Spot rental costs now appear in Cost Trends with Rolling Averages
  - Spot rental costs now appear in Monthly Cost Trend charts (bar chart and list view)
  - Spot rental costs now appear in Seasonal Spending Patterns
  - Spot rental costs now appear in Period Comparison analysis
  - Updated `records_to_dataframe()` to accept SpotRentalBilling records
  - Updated `calculate_monthly_aggregation()` to track spot_rental_cost and spot_rental_count
  - All analytics endpoints now query and include spot rental billing data
  - Added `total_spot_rental_cost` and `spot_rental_count` fields to MonthlyCostSummary schema
  - Monthly Cost Trend chart now displays spot rental as orange stacked bar
  - Spot rental only appears in list view when amount > 0

## [2.17.4] - 2025-12-15

### Fixed
- **Number Input Bug Across All Forms**
  - Fixed critical bug where numeric inputs were incorrectly formatting values (e.g., 500 → 500000, 192.68 → mangled output)
  - Fixed issue where deleting all input left "0100" instead of clearing properly
  - Updated all 13 forms to use `valueAsNumber: true` with React Hook Form for proper number handling
  - Removed `z.coerce` from all Zod schemas and replaced with NaN transformation for optional fields
  - Affected forms: BillingEntry, Fuel, Service, Insurance, Propane, SpotRental, Odometer, Tax, TollTransaction, Reminder, Warranty, VehicleEdit, VehicleWizard
  - Fixed 40+ numeric input fields across the application

## [2.17.3] - 2025-12-14

### Fixed
- **Fifth Wheel Analytics & Reports**
  - Excluded fuel efficiency metrics from fifth wheel analytics (previously showing incorrectly)
  - Fixed cost summary PDF reports to exclude fuel data for fifth wheels
  - Hidden fuel efficiency alerts card for non-motorized vehicles (fifth wheels and trailers)

- **Analytics UI Improvements**
  - Fixed propane analysis bar chart tooltip background (now displays dark theme properly)
  - Fixed spot rental analysis bar chart tooltip background (now displays dark theme properly)
  - Improved tooltip consistency across all analytics charts

- **Type Safety**
  - Fixed TypeScript type errors in FuelRecordForm component for Decimal field handling
  - Fixed PropaneRecordList filter to properly handle string/number type conversions
  - Added proper type conversion helpers for API Decimal values returned as strings

## [2.17.2] - 2025-12-14

### Fixed
- **Spot Rental Form Improvements**
  - Fixed total cost auto-calculation with proper type conversion (resolved `toFixed()` errors)
  - Simplified rate input to single field based on selected rate type (nightly/weekly/monthly)
  - Auto-creates first billing entry when spot rental is created with monthly rate
  - Billing entries now restricted to monthly rate rentals only

- **Propane Tank Management**
  - Fixed decimal validation to accept values like "30.5" in propane gallons field
  - Improved form validation for propane capacity inputs

- **Address Book Enhancements**
  - Fixed address book edit functionality - now properly loads existing address data
  - Corrected form field binding for editing addresses

- **PWA & Service Worker**
  - Fixed service worker MIME type (now served as `application/javascript`)
  - Fixed manifest.json MIME type (now served as `application/json`)
  - Fixed icon files to be served with correct `image/png` MIME type
  - Added explicit root route handler to serve index.html
  - Improved static file serving for PWA functionality

### Changed
- **Billing Entry UI**
  - Updated styling to match dark theme consistently across billing forms
  - Improved visual presentation of billing entry components

## [2.17.1] - 2025-12-14

### Security
- **[HIGH] Fixed Log Injection vulnerabilities in vehicle routes**
  - Prevented potential log injection attacks in vehicle route endpoints
  - Converted f-string logging to parameterized format to prevent log forgery

### Documentation
- **Streamlined README** - Reduced from 455 to 143 lines (68% reduction)
  - Removed verbose configuration examples and troubleshooting details
  - Organized wiki links into clear sections (Getting Started, Features, Configuration, Help)
  - Centered badges and screenshot for improved visual presentation
  - All detailed information now accessible through comprehensive wiki documentation

### Fixed
- **Code Quality** - Fixed ESLint and TypeScript errors in fifth wheel components
  - Resolved type errors in PropaneTab, BillingEntryForm, and related components
  - Removed unused imports and variables
  - Updated bun lockfile to fix CI build issues

## [2.17.0] - 2025-12-13

### Added
- **Electric Vehicle Support**
  - New vehicle types: `Electric` and `Hybrid`
  - kWh tracking for electric vehicle charging records
  - Smart fuel form adapts fields based on vehicle fuel type
  - Electric vehicles show Energy (kWh) field instead of Volume (gallons)
  - Hybrid vehicles show both gallons and kWh fields
  - Dynamic labels: "Price per kWh" for electric, "Charging Station" references
  - Conditional checkboxes: Full Tank and Hauling hidden for electric vehicles
  - Electric-specific tip: "Efficiency metrics (kWh/100mi) are calculated from charging records"

### Changed
- **Smart Fuel Form**
  - Form now conditionally shows/hides fields based on vehicle fuel_type
  - Field visibility logic:
    - Electric: Shows kWh, hides gallons/propane/is_full_tank/is_hauling
    - Hybrid: Shows both gallons and kWh
    - Gas/Diesel: Shows gallons (existing behavior)
    - Propane: Shows propane_gallons
  - Auto-calculation updated to handle both gallons and kWh
  - Missed Fill-up label changes to "Missed Charging Session" for electric vehicles

### Fixed
- **RV Propane Access Bug**
  - RV vehicles now have access to propane tab (previously only Fifth Wheels)
  - Updated `VehicleDetail.tsx` to check for both RV and FifthWheel
  - Updated `Analytics.tsx` propane and spot rental sections for RVs
  - Documentation now correctly reflects RV capabilities

### Technical
- **Database Changes**
  - Migration 019: Added `kwh NUMERIC(8, 3)` column to `fuel_records` table
  - Updated vehicle_type constraint to include 'Electric' and 'Hybrid'
- **Backend Changes**
  - `backend/app/models/fuel.py`: Added kwh field mapping
  - `backend/app/models/vehicle.py`: Updated CheckConstraint for new vehicle types
  - `backend/app/schemas/vehicle.py`: Added Electric/Hybrid to valid_types
  - `backend/app/schemas/fuel.py`: Added kwh validation (0-99999.999, 3 decimal places)
- **Frontend Changes**
  - `frontend/src/types/vehicle.ts`: Added Electric and Hybrid to VehicleType
  - `frontend/src/schemas/vehicle.ts`: Added RV (was missing), Electric, and Hybrid to VEHICLE_TYPES
  - `frontend/src/types/fuel.ts`: Added kwh field to all interfaces
  - `frontend/src/schemas/fuel.ts`: Added optionalKwhSchema validation
  - `frontend/src/schemas/shared.ts`: Created optionalKwhSchema validator
  - `frontend/src/components/FuelRecordForm.tsx`: Major smart form refactor with conditional rendering
  - `frontend/src/pages/VehicleDetail.tsx`: Fixed propane tab visibility for RVs
  - `frontend/src/pages/Analytics.tsx`: Fixed propane/spot rental sections for RVs

## [2.16.0] - 2025-01-28

### Added
- **Fifth Wheel & Trailer Enhancement System**
  - Propane-only tracking for fifth wheels using existing `fuel_records` table
  - Propane tab visible only for fifth wheel vehicles (no fuel/odometer tabs)
  - Spot rental billing entries system for ongoing rental cost tracking
  - Multiple billing entries per rental with billing date, monthly rate, utilities (electric, water, waste)
  - Address book integration with RV Park category filter and autocomplete
  - Auto-fill address when selecting from address book
  - "Save to Address Book?" prompt after creating new spot rentals
  - Fifth wheel analytics showing propane spending trends and spot rental costs
  - Analytics exclude MPG/fuel economy metrics for fifth wheels and trailers
  - Propane analysis section with monthly cost trends and cost per gallon
  - Spot rental analysis section with cumulative costs and monthly averages
  - Billing summary cards showing total billed, billing periods, and monthly average
  - Expandable billing history with "View All Billings" button
  - Auto-calculated billing totals (monthly rate + electric + water + waste)

### Changed
- **Vehicle Type Tab Visibility**
  - Motorized vehicles (Car, Truck, SUV, Motorcycle, RV): Fuel + Odometer tabs
  - Fifth Wheel: Propane tab ONLY (no fuel, no odometer)
  - Trailer: No fuel, no odometer, no propane tabs
  - RVs remain motorized and keep fuel/odometer tabs
- **Spot Rental UI Redesign**
  - Billing summary card displays by default with last billing entry
  - Full billing history expandable via "View All Billings" button
  - Edit/delete buttons for individual billing entries
  - Cumulative totals and monthly averages calculated automatically

### Fixed
- Fifth wheel vehicle type logic - correctly excludes both 'Trailer' and 'FifthWheel' from motorized vehicles
- Propane records filtered client-side: `propane_gallons > 0 && !gallons`
- Billing dates validated within rental check-in/check-out period

### Technical
- **Database Changes**
  - Migration 018: Added `spot_rental_billings` table with FK to `spot_rentals`
  - CASCADE delete ensures billing entries removed when parent rental deleted
  - Existing `fuel_records.propane_gallons` column reused (no schema changes)
- **Backend Changes**
  - New model: `SpotRentalBilling` with relationship to `SpotRental`
  - New endpoints: `/vehicles/{vin}/spot-rentals/{rental_id}/billings` (CRUD)
  - Analytics service: `calculate_propane_costs()` and `calculate_spot_rental_costs()`
  - Fifth wheel detection in analytics route skips fuel economy calculations
  - Eager loading with `selectinload(SpotRental.billings)` prevents N+1 queries
- **Frontend Changes**
  - New components: `PropaneRecordForm`, `PropaneRecordList`, `PropaneTab`, `BillingEntryForm`
  - Updated types: `SpotRentalBilling` interfaces and validation schemas
  - Helper functions: `getBillingTotal()`, `getMonthlyAverage()`, `getLastBilling()`
  - Address book autocomplete integration in `SpotRentalForm`
  - Analytics conditional sections based on vehicle type

### Documentation
- Added comprehensive implementation summary at `/srv/raid0/docker/documents/history/mygarage/2025-01-28-fifth-wheel-enhancements.md`
- Total: 5 backend files created, 8 backend files modified, 7 frontend files created, 6 frontend files modified

## [2.15.1] - 2025-12-11

### Security
- **CRITICAL: Updated React to 19.2.3** - Patches CVE-2025-55182 (CVSS 10.0), a remote code execution vulnerability actively exploited in the wild
  - Updated `react` from 19.2.0 to 19.2.3
  - Updated `react-dom` from 19.2.0 to 19.2.3
  - Updated `react-is` from 19.2.0 to 19.2.3
  - Includes enhanced loop protection for React Server Functions

### Changed
- **Frontend Dependencies** - Updated all low-risk dependencies for improved performance and security
  - Updated `vite` from 7.2.4 to 7.2.7 (security fix for request-target validation)
  - Updated `@testing-library/jest-dom` from 6.6.3 to 6.9.1 (new accessibility matchers)
  - Updated `@testing-library/react` from 16.1.0 to 16.3.0
  - Updated `@testing-library/user-event` from 14.5.2 to 14.6.1
  - Updated `@typescript-eslint/eslint-plugin` from 8.48.1 to 8.49.0
  - Updated `@typescript-eslint/parser` from 8.48.1 to 8.49.0
  - Updated `typescript-eslint` from 8.48.1 to 8.49.0
  - Updated `jsdom` from 27.2.0 to 27.3.0
  - Updated `react-hook-form` from 7.67.0 to 7.68.0 (new FormStateSubscribe component)
  - Updated `react-router-dom` from 7.9.6 to 7.10.1 (React Router v7 stabilization fixes)

- **Backend Dependencies** - Updated ruff linter with new features and improved performance
  - Updated `ruff` from 0.7.0 to 0.14.9
  - New RUF100 rule for detecting unused suppressions (preview mode)
  - Improved performance with faster line index computation
  - Better rule accuracy (S506, B008, D417 improvements)

### Fixed
- **Code Quality** - Fixed 26 linting violations identified by ruff 0.14.9
  - Fixed 17 E712 violations: Changed SQLAlchemy boolean comparisons from `== True/False` to `.is_(True/False)`
  - Fixed 5 F841 violations: Marked intentionally unused ownership validation variables with `_`
  - Fixed 4 F401 violations: Added `# noqa: F401` to imports used for availability checking
- **Configuration** - Updated ruff configuration to fix deprecation warning
  - Moved `per-file-ignores` from top-level to `[tool.ruff.lint]` section in pyproject.toml

## [2.15.0] - 2025-12-11

### Added
- **Unit Conversion System** - Per-user Imperial/Metric unit preferences
  - Full support for distance (mi/km), volume (gal/L), fuel economy (MPG/L/100km)
  - Per-user preferences stored in user settings
  - Optional "Show Both Units" mode displays both systems simultaneously (e.g., "25 MPG (9.4 L/100km)")
  - Applied across all forms: Fuel, Odometer, Service records
  - Applied across all displays: Dashboard, Analytics, Record lists
  - Dynamic chart labels and tooltips adapt to user preference
  - Canonical storage pattern: all data stored in Imperial, converted at display time
  - Comprehensive conversion utilities: `UnitConverter` and `UnitFormatter` classes
  - See [docs/UNIT_CONVERSION.md](docs/UNIT_CONVERSION.md) for technical details

- **Vehicle Archive System** - Safe vehicle archiving with complete data preservation
  - Replace dangerous "Delete" with "Archive" workflow
  - Archive metadata: reason, sale price, sale date, notes
  - Dashboard visibility toggle for archived vehicles
  - Visual watermark on dashboard cards for archived vehicles (diagonal red "ARCHIVED" banner)
  - Un-archive capability to restore vehicles to active status
  - Permanent delete only available after archiving
  - Preserves all records: service, fuel, odometer, documents, photos, notes
  - Archived vehicles list in Settings with management actions
  - Archive reasons: Sold, Traded, Totaled, Donated, End of Lease, Other
  - See [docs/ARCHIVE_SYSTEM.md](docs/ARCHIVE_SYSTEM.md) for complete guide

### Changed
- **Dashboard Filtering** - Now shows active vehicles + archived vehicles with visibility enabled
- **Vehicle Detail Page** - "Delete" button replaced with "Remove Vehicle" (archive workflow)
- **VehicleStatisticsCard** - Added unit conversion for odometer and fuel economy displays
- **Analytics Page** - All charts and tables now respect unit preferences
  - Fuel Economy chart Y-axis shows "MPG" or "L/100km" based on preference
  - All statistics, tables, and tooltips display in user's preferred units

### Fixed
- **Archive System - Authentication Mode Compatibility**
  - Archive endpoints now work correctly in `auth_mode='none'` without requiring login
  - CSRF middleware now skips validation when `auth_mode='none'`
  - Archived vehicles with NULL `user_id` now visible to all users in authenticated modes
  - Dashboard properly refreshes after archiving a vehicle
  - Archive watermark positioning corrected (no longer cut off at top edge)

- **Unit Preferences - Non-Authenticated Support**
  - Unit preferences now work in `auth_mode='none'` using localStorage
  - Settings page shows Unit System and Archived Vehicles sections regardless of auth mode
  - Unit preferences persist across authentication mode changes

### Technical
- Added database columns: `archived_at`, `archive_reason`, `archive_sale_price`, `archive_sale_date`, `archive_notes`, `archived_visible`
- New backend endpoints: `/api/vehicles/{vin}/archive`, `/api/vehicles/{vin}/unarchive`, `/api/vehicles/archived/list`
- Archive endpoints use `optional_auth` for compatibility with all authentication modes
- CSRF middleware checks `auth_mode` setting before enforcing token validation
- New frontend components: `VehicleRemoveModal`, `ArchivedVehiclesList`
- New React hooks: `useUnitPreference` for accessing unit preferences (with localStorage fallback)
- New utility classes: `UnitConverter` (conversion methods), `UnitFormatter` (display formatting)
- Dashboard endpoint filtering: `WHERE archived_at IS NULL OR (archived_at IS NOT NULL AND archived_visible = TRUE)`
- Dashboard uses `useLocation` hook to trigger reload on navigation
- Archived vehicles query includes NULL `user_id` vehicles for authenticated users

### Documentation
- Added [docs/UNIT_CONVERSION.md](docs/UNIT_CONVERSION.md) - Complete unit conversion system guide
- Added [docs/ARCHIVE_SYSTEM.md](docs/ARCHIVE_SYSTEM.md) - Complete vehicle archive system guide
- Updated [README.md](README.md) - Added new features to key features list and quick links

## [2.14.4] - 2025-12-10

### Fixed
- **CI/CD Failures** - Fixed GitHub Actions workflow failures in frontend and Docker build jobs
  - Fixed bun.lock dependency mismatch causing `bun install --frozen-lockfile` to fail
  - Updated bun.lock to match lucide-react 0.556.0 from package.json
  - Resolved "Process completed with exit code 1" errors in CI dependency installation
  - Fixed Docker multi-stage build failures during frontend dependency installation

- **Vitest Integration** - Fixed test runner compatibility issues with Bun 1.3.4 in CI environment
  - Changed test command from `bun test --run` to `bun run test:run` to use Vitest instead of Bun's native test runner
  - Fixed 'document is not defined' errors caused by Bun's test runner not setting up jsdom environment
  - Added explicit vitest.config.ts as temporary workaround for Bun 1.3.4 CI compatibility
  - Bun 1.3.4 doesn't load test config from vite.config.ts in GitHub Actions environment

### Technical Notes
- CI now passes all three jobs: Frontend Tests, Backend Tests, Docker Build Test
- Lock file sync required after manual package.json version changes
- Vitest configuration duplication (vite.config.ts + vitest.config.ts) is temporary until Bun 1.4+ improves integration

## [2.14.3] - 2025-12-09

### Changed
- **[BREAKING] Migrated frontend from Node.js 25 to Bun 1.3.4 runtime**
  - Package manager: npm → bun
  - Lockfile: package-lock.json → bun.lock
  - Docker base image: node:25-alpine → oven/bun:1.3.4-alpine
  - ~10-25x faster dependency installation (2-5s vs 30-60s)
  - ~40-60% smaller Docker images
  - All development commands now use `bun` instead of `npm`

### Developer Impact
- **Install Bun 1.3.4+ for local development**: https://bun.sh/docs/installation
- Run `bun install` instead of `npm ci`
- Run `bun dev` instead of `npm run dev`
- Run `bun test` instead of `npm test`
- See [DEVELOPMENT.md](DEVELOPMENT.md) for full guide

### Infrastructure
- Vite 7.2.4 bundler retained (no changes to build output)
- Vitest test runner retained (all tests unchanged)
- Backend unchanged (Python 3.14 + FastAPI + Granian)
- Zero application code changes
- Production deployment compatible (same Docker interface)
- CodeQL security scanning compatible

### Performance Improvements
- Package install: ~10-25x faster (19s vs 30-60s)
- Build time: ~1.5-2x faster (3s vs 4-5s)
- Docker image: ~40-60% smaller
- CI/CD runtime: ~2x faster

### Added
- Added [compose.dev.yaml](compose.dev.yaml) for hot reload development with Bun + Vite HMR

### Documentation
- Added comprehensive [DEVELOPMENT.md](DEVELOPMENT.md) guide
- Updated [README.md](README.md) with Bun installation and usage
- Updated wiki: Installation, Home, Troubleshooting guides
- Updated SOPs: dev-sop.md, git-sop.md

### Migration Notes
- **Phase 1 complete**: Runtime swap to Bun while keeping Vite bundler
- **Phase 2 evaluation**: Consider Bun.build() in 6-12 months when manual chunk splitting is supported
- Rollback instructions included in Dockerfile comments

## [2.14.2] - 2025-12-04

### Security
- **[CRITICAL] Fixed Server-Side Request Forgery (SSRF) vulnerabilities (CWE-918)**
  - Created comprehensive URL validation utility (`backend/app/utils/url_validation.py`)
  - Fixed SSRF in OIDC service (`backend/app/services/oidc.py:100`) - prevents access to internal services
  - Fixed SSRF in NHTSA service (`backend/app/services/nhtsa.py:48`) - validates API URLs
  - Protection includes: blocks private IPs (RFC 1918, RFC 4193), loopback, link-local, AWS metadata endpoint
  - DNS rebinding protection and domain allowlisting support
  - All HTTP requests to external services now validated

- **[HIGH] Fixed Log Injection vulnerabilities (CWE-117) - 200+ instances across 44 files**
  - Converted all f-string logging to parameterized logging format
  - Prevents log forgery attacks via newline injection
  - Created automated remediation tool (`fix_log_injection.py`)
  - Affected files: all routes/, services/, utils/, migrations/, and core modules

- **[HIGH] Fixed Secret Exposure in Logs**
  - Created `mask_secret()` function to safely log sensitive values
  - Fixed 4 instances of OIDC client secret exposure in logs
  - Secrets now show only first/last 4 chars (e.g., `oidc_****...****_abcd`)

- **[HIGH] Fixed Path Injection vulnerabilities (CWE-22)**
  - Added defense-in-depth path validation in photo deletion (`backend/app/routes/photos.py:250,259`)
  - Validates resolved paths are within PHOTO_DIR to prevent traversal attacks
  - Enhanced with `validate_path_within_base()` security checks

- **[MEDIUM] Fixed postMessage Origin Validation (CWE-20291)**
  - Added strict same-origin validation in service worker (`frontend/public/sw.js:147`)
  - Prevents XSS and message spoofing from unauthorized origins
  - Rejects messages with console warning for security monitoring

### Changed
- **Exception Handling** - Verified stack trace exposure properly handled
  - Production mode (default): Generic error messages only, no internal details
  - Debug mode: Detailed traces for development only
  - Error handlers in `backend/app/utils/error_handlers.py` provide secure responses

### Added
- **New Security Utilities**
  - `backend/app/utils/url_validation.py` - Comprehensive SSRF protection (447 lines)
  - `backend/app/exceptions.py` - Added `SSRFProtectionError` exception class
  - `fix_log_injection.py` - Automated log injection remediation script

### Fixed
- **Code Quality Improvements** - Resolved 101 CodeQL NOTE-level alerts
  - Removed 59 unused imports from 39 Python files (automated)
  - Added explanatory comments to 8 empty except blocks (optional dependency checks)
  - Renamed 9 unused local variables to `_` for intentionally unused values
  - Fixed useless comparison in frontend user count display
  - Documented 3 Pydantic validator false positives (require `cls` parameter)
  - Documented 3 pytest.skip false positives (raises exception, never returns None)

### Documentation
- **SECURITY.md** - Added comprehensive CodeQL Security Analysis section
  - Documented all 140 fixed vulnerabilities (2 CRITICAL, 119 HIGH, 1 MEDIUM)
  - Documented 17 false positives with justification
  - Listed 136 deferred code quality items (NOTE level)
  - Updated security changelog for v2.14.2
- **Cyclic Imports** - Documented 47 cyclic import alerts for future architectural refactoring
  - Saved to `/srv/raid0/docker/documents/history/mygarage/2025-12-04-cyclic-imports-deferred.txt`
  - Includes recommended fixes (TYPE_CHECKING, dependency injection, lazy imports)

### Technical Notes
- All security and code quality fixes are backward compatible
- No API changes or breaking changes
- Total files modified: 86 (47 security + 39 code quality)
- CodeQL analysis: 241/272 alerts resolved (140 security + 101 code quality)
- Remaining 47 alerts are cyclic imports (architectural issue, deferred to refactoring sprint)

## [2.14.1] - 2025-12-03

### Added
- **Single-Source-of-Truth Version Management**
  - Backend now reads version from `pyproject.toml` automatically at runtime
  - Added `get_version()` function using Python's built-in `tomllib` parser
  - Version bumps now only require updating 2 files instead of 3
  - Eliminates version drift between config.py and pyproject.toml
  - Updated Dockerfile to copy `pyproject.toml` into production image

### Changed
- **Zod v4 API Migration** - Updated all validation schemas to use Zod v4 API patterns
  - Removed deprecated `required_error` and `invalid_type_error` parameters from schemas
  - Simplified error messages using single `message` parameter
  - Updated z.enum `errorMap` syntax to new `message` format
  - Removed unnecessary `z.preprocess()` wrappers that were causing type inference issues
  - React Hook Form's zodResolver automatically handles empty string → undefined conversion

- **Form Type Safety Improvements**
  - Fixed defaultValues type mismatches across 15+ form components
  - Changed numeric field defaults from `.toString() || ''` to `?? undefined` pattern
  - Fixed boolean field defaults using `??` instead of `||` to preserve explicit false values
  - Improved type inference for all form schemas (now return proper types instead of `unknown`)

- **Test Infrastructure Updates**
  - Changed `global` to `globalThis` for Node.js/browser compatibility in test setup
  - Removed unused imports and variables across test files

### Fixed
- **TypeScript Compilation Errors** - Resolved 100+ TypeScript errors caused by Zod v4 API changes
  - Fixed all schema validation patterns to match Zod v4 requirements
  - Fixed form component type mismatches for numeric and boolean fields
  - Fixed null safety issues in title length checks and property access
  - Removed unused imports and watch variables flagged by TypeScript strict mode

### Dependencies
- **Frontend**: Updated jsdom from 25.0.1 to 27.2.0 (Dependabot security update)

### Technical Notes
- All changes are backward compatible - no validation rules or API contracts changed
- Build passes successfully with Vite
- All 28 unit tests passing
- 49 non-blocking TypeScript warnings remain (type inference cascades from resolver types)

## [2.14.0] - 2025-12-01

### Added
- **Multi-User Management System**
  - Database setting `multi_user_enabled` to control user creation (default: false)
  - Backend enforcement: blocks user creation when multi-user mode is disabled
  - Admin password reset endpoint (`PUT /auth/users/{id}/password`) for local auth users only
  - Multi-User Management card in Settings > System (admin-only, local auth only)
  - Toggle switch to enable/disable multi-user mode
  - User preview showing first 3 users with avatars
  - "Add User" button to create new accounts
  - "Manage All Users" button to access full user management interface
  - User Management modal with:
    - Searchable user table (by username, email, or full name)
    - Role badges (Admin/User)
    - Status badges (Active/Inactive)
    - Auth method badges (OIDC/Local)
    - Edit user details
    - Reset password (local users only)
    - Enable/disable user accounts
    - Delete users (cannot delete yourself)
  - Add/Edit User modal with:
    - Username field (disabled in edit mode)
    - Email field (required)
    - Full name field (optional)
    - Password fields with strength indicator
    - Password visibility toggles
    - Role selector (Admin/User)
    - Active status checkbox
    - OIDC user badge (when applicable)
  - Delete User modal with:
    - User information display
    - Data impact warnings (vehicles, service records, fuel records)
    - Type "DELETE" confirmation requirement
    - Admin badge warning for admin users
  - Security safeguards:
    - Last admin protection: cannot disable the only active admin
    - Last admin protection: cannot change role of the only active admin
    - Self-deletion prevention: users cannot delete their own account
    - Warning tooltips for disabled actions
    - Confirmation dialogs for destructive operations

### Changed
- Settings > System page now uses two-column CSS Grid layout:
  - Left column: System Configuration + Multi-User Management
  - Right column: Authentication Mode + Change Password

### Fixed
- Button styling consistency across multi-user management components:
  - Change Password button now uses correct theme (`bg-gray-700 border border-gray-600`)
  - Create/Update button in Add/Edit User modal now uses correct theme
  - All buttons now match the application's standard gray button style

## [2.13.0] - 2025-12-01

### Added
- **OIDC Username-Based Account Linking with Password Verification**
  - Prevents duplicate account creation (username1, username2, etc.) during OIDC login
  - When username matches but email differs, users are prompted to verify their password
  - New database table `oidc_pending_links` for temporary link tokens (migration 015)
  - New frontend page `/auth/link-account` for password verification
  - Security features:
    - Token expiration: 5 minutes (configurable via `oidc_link_token_expire_minutes`)
    - Max password attempts: 3 (configurable via `oidc_link_max_password_attempts`)
    - Rate limiting: 5 requests/minute on link endpoint
    - One-time use tokens (deleted after successful link)
    - Comprehensive audit logging (success and failure)
  - Edge case handling:
    - Token expiration with user-friendly error messages
    - Maximum attempt lockout
    - OIDC-only user detection (no password)
    - Conflict prevention (already linked to different provider)
    - Inactive user checks
  - Backward compatible with existing OIDC flows (email-based linking still works)
  - Files added:
    - `backend/app/exceptions.py` - PendingLinkRequiredException
    - `backend/app/models/oidc_pending_link.py` - Pending link model
    - `backend/app/migrations/015_add_oidc_pending_links.py` - Database migration
    - `frontend/src/pages/LinkAccount.tsx` - Password verification UI
  - Files modified:
    - `backend/app/services/settings_init.py` - Added 2 new settings
    - `backend/app/services/oidc.py` - Added 3 helper functions, modified user creation logic
    - `backend/app/routes/oidc.py` - Modified callback handler, added `/link-account` endpoint
    - `frontend/src/App.tsx` - Added route for link account page

## [2.13.0] - 2025-11-30

### Added
- **Code Quality Refactoring (Phase 2)**
  - Complete service layer architecture for business logic separation
    - `VehicleService` (226 lines) - Vehicle CRUD operations with integrated authorization
    - `ServiceRecordService` (366 lines) - Service record management with N+1 query optimization
    - `FuelRecordService` (486 lines) - Fuel tracking with MPG calculations and caching
    - `PhotoService` (179 lines) - Photo management and thumbnail generation
  - Photo management extracted to dedicated router (`/app/routes/photos.py`, 448 lines, 7 endpoints)
  - Average MPG calculation now cached (5-minute TTL) for performance
  - Legacy photo hydration moved to one-time migration script (removed from request hot path)
  - Database migration 014: `014_hydrate_legacy_photos.py` for one-time photo metadata population
- **Authentication Mode 'None' Implementation**
  - Support for running application without authentication in development environments
  - Frontend centralized auth_mode state in AuthContext (single API call to `/settings/public`)
  - Smart authentication dependencies check `auth_mode` setting before enforcing
  - `auth_mode='none'` allows guest access (user = None) with full permissions
  - Settings UI allows changing Authentication Mode to "None" with security warnings
  - Frontend ProtectedRoute respects `auth_mode` from context (no duplicate API calls)

### Changed
- **Massive Code Reduction and Organization (Phase 2)**
  - `vehicles.py`: 1,002 → 316 lines (69% reduction)
  - `service.py`: 404 → 185 lines (54% reduction)
  - `fuel.py`: 487 → 165 lines (66% reduction)
  - Total: 1,227 lines removed from route files (average 63% reduction)
  - Route handlers now focused purely on HTTP concerns, business logic in service layer
  - Removed redundant `_sanitize_filename` function (using centralized utils version with better validation)
  - Consolidated duplicate VIN decode endpoints with shared `_decode_vin_helper()` function
  - All photo endpoints maintain backward compatibility with authorization checks in place
- **Authentication Architecture Updates**
  - `require_auth()` now checks `auth_mode` setting: returns None when disabled, enforces when enabled
  - `get_current_admin_user()` checks `auth_mode` first: returns None when disabled (allows all access)
  - All helper functions accept `Optional[User]` for type safety with null checks
  - `get_vehicle_or_403()` and `check_vehicle_ownership()` handle None users (grant full access)
  - Vehicle/Service/Fuel service layers accept `Optional[User]`, show all data when user is None
  - Settings endpoints split: `/api/settings/public` (no auth) vs `/api/settings` (admin only)
  - All 100+ endpoints now work seamlessly with `auth_mode='none'`

### Fixed
- **Code Quality Improvements (Phase 3 - 71% reduction in linting issues)**
  - Fixed F821 (undefined name): Added missing `Document` import in [vehicle.py:187](backend/app/models/vehicle.py#L187)
  - Fixed E722 (bare except): Replaced with specific `ValueError` in [insurance.py:129](backend/app/services/document_parsers/insurance.py#L129)
  - Auto-fixed 128 actionable issues via ruff (unused imports, empty f-strings, boolean comparisons, unused variables)
  - Reduced total ruff issues from 181 → 53 (71% reduction)
  - Remaining 53 issues are intentional design patterns (documented in `pyproject.toml`)
    - E402 (46 issues): Imports after code for FastAPI initialization order and circular dependency resolution
    - F401 (7 issues): Unused imports in try/except blocks for optional dependency checks
  - Added comprehensive ruff configuration with per-file ignores
- **Authentication Flow Improvements**
  - Fixed CSRF token endpoint to work without authentication when `auth_mode='none'`
  - Fixed ProtectedRoute and Layout to use `/settings/public` instead of admin-only endpoint
  - Eliminated ERROR logs ("No credentials provided") on page load before authentication
  - CSRF endpoint now uses `optional_auth` dependency, returns `{"csrf_token": None}` when disabled
  - Frontend no longer makes duplicate API calls to check auth_mode (centralized in AuthContext)
  - Resolved infinite loop issue (3 components independently calling `/settings/public` → 200+ requests)
- **Frontend Validation Error Serialization**
  - Fixed `TypeError: Object of type ValueError is not JSON serializable` in error handlers
  - Validation errors now properly converted to JSON-serializable format before response
- **Auth Mode 'None' Backend Validation**
  - Removed overly restrictive validation blocking `auth_mode='none'` changes (kept warning logs only)
  - Fixed AttributeError crashes from None user references in authorization helpers
  - Fixed 500 errors when accessing endpoints with `auth_mode='none'` enabled
  - Settings page now accessible without authentication when auth is disabled

### Security
- **CRITICAL: Authentication & Authorization Hardening (Phase 1)**
  - All vehicle data endpoints now require authentication via `require_auth` dependency
  - Implemented per-vehicle authorization - users can only access their own vehicles
  - Added `user_id` column to vehicles table with foreign key to users (database migration 013)
  - Admin users retain access to all vehicles for support purposes
  - Production safeguard: `auth_mode='none'` blocked in production without explicit `MYGARAGE_ALLOW_AUTH_NONE=true` flag
  - Startup warning displayed when `auth_mode='none'` is active
  - Authentication dependencies: `require_auth()` (smart enforcement) vs `optional_auth()` (never enforces)
  - Authorization helpers: `get_vehicle_or_403()`, `check_vehicle_ownership()` with None user support
  - 24+ endpoints hardened: vehicles, service records, fuel records, photos, settings
  - Public settings endpoint (`/api/settings/public`) works without authentication for frontend initialization
  - Prevents unauthenticated data access and cross-user data leakage in production
  - Allows development without authentication when explicitly configured
- **Dependency Security Validation (Phase 3)**
  - Zero vulnerabilities found in 79 scanned packages (Safety v3.7.0)
  - All dependencies up-to-date with no known CVEs
  - Key packages verified: fastapi 0.123.0, sqlalchemy 2.0.29, pillow 12.0.0, argon2-cffi 25.1.0
- **Code Security Validation (Phase 3)**
  - Bandit scan: Only 2 findings, both acceptable design choices
    - 0.0.0.0 binding (required for Docker container networking)
    - MD5 for cache keys (non-cryptographic use case with `usedforsecurity=False`)
  - No actual security vulnerabilities detected in 41,554 lines of code
  - Strong security posture validated by automated scanning

### Performance
- **Service Layer Optimizations**
  - MPG calculation now cached with 5-minute TTL (automatic invalidation on data changes)
  - Photo hydration removed from request hot path (one-time migration instead)
  - N+1 query optimizations in ServiceRecordService (pre-fetches attachment counts via JOIN)
  - Reduced code size improves application load time and memory footprint
- **Authentication Flow Optimization**
  - Single API call to check `auth_mode` instead of 3 duplicate calls
  - Resolved rate limit issues (200+ requests to `/settings/public` → 1 request)
  - Centralized state management prevents redundant network requests

### Technical Notes
- **Service Layer Architecture**: Implements dependency injection, integrated authorization, complete business logic separation from HTTP layer
- **Type Safety**: All functions use `Optional[User]` to force explicit null handling throughout codebase
- **Smart Authentication**: Functions check `auth_mode` setting dynamically - no hardcoded auth bypass logic
- **Graceful Degradation**: None users represent guest access with full permissions when auth is disabled
- **Code Quality**: 71% reduction in linting issues, 69% reduction in main route file, production-ready code
- **Backward Compatibility**: All API contracts maintained, photo endpoints work identically after extraction
- Database migrations: 013 (user_id for multi-user support), 014 (legacy photo hydration)

## [2.12.0] - 2025-11-28

### Added
- **Multi-Service Notification System** - Expanded from ntfy-only to 7 notification providers
  - **ntfy** - Self-hosted push notifications with optional token authentication
  - **Gotify** - Self-hosted push notification server
  - **Pushover** - iOS/Android push notifications
  - **Slack** - Team channel notifications via webhooks
  - **Discord** - Discord channel notifications via webhooks
  - **Telegram** - Bot-based notifications
  - **Email** - SMTP-based email notifications (with STARTTLS support)
  - Unified NotificationDispatcher with priority-based retry logic
  - Per-service test endpoints (`/api/notifications/test/{service}`)
  - Configurable retry attempts and delays with service-specific multipliers
  - Event-type toggles: recalls, service due/overdue, insurance/warranty expiring, milestones

- **Frontend Notification Configuration UI**
  - Sub-tab navigation for switching between notification providers
  - Individual configuration forms for each service with enable toggle, credentials, and test button
  - Green dot indicators showing which services are enabled
  - Unified Event Notifications card with expandable sections
  - Advance warning day configuration for insurance, warranty, and service reminders
  - Two-column responsive layout (service config + event settings)

### Changed
- Backend notification architecture refactored to abstract base class pattern
- Settings system expanded with 24 new notification-related keys
- Notification services use async HTTP (httpx) and async SMTP (aiosmtplib)

## [2.11.0] - 2025-11-26

### Added
- **Frontend HTTP Error Handler** - New utility for consistent error message handling
  - `httpErrorHandler.ts` maps HTTP status codes to user-friendly messages
  - `parseApiError()` - Full error parsing with status, message, retry hints
  - `getErrorMessage()` - Simple error message extraction
  - `getActionErrorMessage()` - Context-aware messages ("Failed to save...")
  - Re-exported from `api.ts` for convenient access throughout frontend

### Changed
- **Error Handling Standardization** - Refactored generic exception handlers to use specific exception types
  - Reduced generic `except Exception as e:` handlers from ~120 to ~71 (40% reduction)
  - API routes now use specific exceptions: `IntegrityError`, `OperationalError`, `httpx.*`, `FileNotFoundError`, etc.
  - Improved HTTP status codes: 409 for conflicts, 503 for database unavailable, 504 for timeouts
  - Better error messages that don't expose internal details
  - Remaining generic handlers are intentional fallbacks (CSV import rows, OCR, migrations)

### Fixed
- **Backup Creation Logout Bug** - Fixed issue where creating backups would log users out
  - Exempted `/api/backup/*` routes from CSRF protection (already protected by JWT authentication)
  - Backup endpoints are idempotent with no user input, making CSRF protection redundant
  - Added CSRF token storage validation to catch sessionStorage failures early
  - Added console warnings when CSRF tokens are missing on state-changing requests
  - Removed duplicate CSRF token cleanup from middleware (performance optimization)

## [2.10.0] - 2025-11-23

### Security
- **CRITICAL: CSRF Protection** - Implemented synchronizer token pattern for cross-site request forgery protection
  - Added `csrf_tokens` database table with 24-hour token expiration
  - CSRF tokens automatically generated on login (both local and OIDC)
  - Middleware validates CSRF tokens on all state-changing operations (POST/PUT/PATCH/DELETE)
  - Tokens returned in login response for frontend integration
  - Automatic cleanup of expired tokens on logout and login

- **CRITICAL: Settings Endpoint Security** - Fixed privilege escalation vulnerability
  - **BREAKING**: Split settings endpoints - `/api/settings/public` (no auth) for initialization, `/api/settings` (admin-only) for management
  - All settings CRUD operations now require admin privileges (`get_current_admin_user`)
  - Public endpoint returns only whitelisted settings: `auth_mode`, `app_name`, `theme`
  - Prevents unauthorized users from reading/modifying sensitive configuration (OIDC secrets, SMTP credentials, etc.)

- **HIGH: JWT Cookie Security** - Auto-detect secure cookie flag based on environment
  - `jwt_cookie_secure` now auto-detects: `Secure=true` in production (`debug=false`), `Secure=false` in development
  - Prevents session token exposure over unencrypted HTTP in production
  - Explicit override available via `JWT_COOKIE_SECURE` environment variable
  - Default changed from `false` to environment-aware

- **MEDIUM: OIDC State Persistence** - Database-backed state storage for multi-worker reliability
  - Added `oidc_states` database table with 10-minute expiration
  - Replaces in-memory dictionary storage
  - Supports multi-worker deployments and container restarts during authentication flows
  - State validation and one-time-use enforcement via database

- **LOW: SQLite Pool Configuration** - Conditional pool settings for database compatibility
  - Pool configuration now only applied to PostgreSQL/MySQL
  - SQLite uses appropriate NullPool automatically
  - Prevents future SQLAlchemy compatibility issues

### Changed
- **Database Migration 012**: Added `csrf_tokens` and `oidc_states` tables with indexes
- CORS middleware now allows `X-CSRF-Token` header
- Login and logout endpoints updated to manage CSRF tokens
- OIDC callback endpoint updated to generate CSRF tokens
- Settings routes refactored for public/admin separation

### Technical Notes
- Frontend integration required: Store CSRF token from login response, send in `X-CSRF-Token` header for mutations
- Addresses Codex security audit findings: HIGH and MEDIUM risk items resolved
- Version bump: 2.8.0 → 2.10.0 (skipped 2.9.0 to align with frontend)

## [2.8.0] - 2025-11-23

### Added
- **Garage Analytics Enhancements**
  - CSV export functionality for garage-wide data analysis
  - PDF export with professional garage report generation
  - Garage Analytics Help Modal with comprehensive feature documentation
  - Rolling average trend lines (3-month and 6-month) on monthly spending chart
  - Visual spending trend analysis with smooth overlay indicators

- **Individual Vehicle Analytics Enhancements**
  - CSV export for vehicle-specific analytics data
  - PDF export with detailed vehicle reports
  - Export functionality mirrors garage analytics capabilities
  - Consistent export button styling across both analytics pages

### Changed
- Standardized export button UI across Garage and Vehicle Analytics pages
- Updated button styling to use garage theme colors for consistency
- Removed "Export" prefix from button labels (now just "CSV" and "PDF")

### Technical Notes
- Added `garage-primary`, `garage-primary-dark`, `success`, and `danger` color classes to Tailwind theme
- Frontend analytics pages now fully support data export workflows
- Export buttons use consistent `bg-garage-surface` styling with theme-aware hover states

## [2.7.0] - 2025-11-23

### Added
- **OpenID Connect (OIDC) / SSO Authentication**
  - Complete OIDC authentication integration with support for external identity providers (Authentik, Keycloak, etc.)
  - "Sign in with SSO" button on login page with dynamic provider name display
  - OIDC callback success page with automatic token handling and redirect
  - Email-based account linking - automatically links OIDC accounts to existing local accounts via verified email
  - Dual authentication support - users can login with either password OR OIDC after linking
  - Admin UI for OIDC configuration in Settings → System → OIDC tab
    - Provider configuration: Issuer URL, Client ID/Secret, Scopes
    - Auto-generated redirect URI display
    - Test connection functionality with detailed result feedback
    - Claim mapping configuration (username, email, full name)
    - Group-based admin role mapping
    - Authentik setup guide with step-by-step instructions
  - Database schema additions: `oidc_subject`, `oidc_provider`, `auth_method` fields on User model
  - 12 new OIDC settings with defaults and validation
  - `/api/auth/oidc/config` - Public OIDC configuration endpoint
  - `/api/auth/oidc/login` - OIDC flow initiation endpoint
  - `/api/auth/oidc/callback` - Provider callback handler
  - `/api/auth/oidc/test` - Admin-only connection testing endpoint

### Security
- **OIDC Security Features**
  - CSRF protection via state parameter validation (10-minute expiration)
  - Replay attack protection via nonce validation in ID tokens
  - JWT signature verification using provider's JWKS public keys
  - Issuer claim validation (prevents token reuse from other providers)
  - Audience claim validation (ensures tokens issued for MyGarage)
  - Expiration validation on all tokens
  - NULL password protection - OIDC-only users cannot authenticate via password login
  - Made `hashed_password` column nullable to support OIDC-only users (migration 011)

### Changed
- Authentication system now supports multiple auth methods (local password + OIDC)
- User model `hashed_password` field is now nullable (OIDC-only users have NULL password)
- Login page conditionally displays SSO button based on OIDC configuration

### Dependencies
- **Backend**: Added `authlib>=1.6.5` for OIDC/OAuth2 authentication

### Technical Notes
- Backend implementation: 532-line OIDC service with complete OAuth2 flow
- Frontend implementation: OIDC success page, login page SSO integration, settings UI
- Database migration 011 applied to support OIDC fields
## [2.6.0] - 2025-11-22

### Added
- **Light/Dark Theme System**
  - User-selectable theme toggle in Settings → System tab
  - Comprehensive light theme for all pages and components
  - React Big Calendar fully themed for both light and dark modes
  - Theme preference persisted in both localStorage (instant) and database (cross-device sync)
  - ThemeContext provider for global theme state management
  - Sun/Moon icon toggle UI with visual active state indication
  - Default theme remains dark mode for existing users
  - Tailwind v4 CSS variable architecture for clean theme switching
  - Refactored 48+ components to use semantic theme-aware classes
  - Light mode color palette: white cards (#ffffff) on light gray background (#f3f4f6)
  - Dark mode color palette: slate cards (#1a1f28) on dark background (#0a0e14)

### Fixed
- **Light Mode Styling Issues**
  - Removed 200+ hardcoded dark gray button styles (`bg-gray-700`) across all components
  - Replaced with semantic `.btn-primary` class that adapts to both themes
  - Fixed modal overlays being too harsh in light mode (50% → 30% opacity)
  - Fixed badge colors not adapting to light mode background
  - Fixed text contrast issues with hardcoded gray colors
  - Corrected CSS architecture to properly use Tailwind v4 `@theme` directive
  - Eliminated redundant CSS variable overrides
  - Removed all `!important` hacks - proper specificity through CSS layers

### Security
- **Password Hashing Migration: Bcrypt → Argon2**
  - Migrated from bcrypt 5.0.0 to Argon2id (argon2-cffi 25.1.0)
  - Argon2id is the current OWASP recommended password hashing algorithm
  - Hybrid verification system supports both legacy bcrypt and new Argon2 hashes
  - Auto-rehashing: User passwords transparently upgraded to Argon2 on next login
  - No password resets required - zero downtime migration
  - Removed 72-byte password length limitation (bcrypt restriction)
  - Argon2 parameters: time_cost=2, memory_cost=102400 (100MB), parallelism=8
  - Migration tracking via automated database migration system (migration 010)
  - bcrypt temporarily retained for gradual migration support

### Changed
- Tailwind CSS dark mode enabled via class-based switching
- Theme preference stored in global settings table with category 'general'
- CSS architecture updated to support dynamic theme switching via CSS variables

## [2.5.2] - 2025-11-22

### Changed
- **Automated Database Migration System**
  - Migrations now run automatically on container startup
  - Added `schema_migrations` tracking table
  - Renamed migration files with numeric prefixes for ordering
  - Extracted inline migrations from database.py to standalone files
  - Prevents schema drift between development and production
  - No manual migration execution required after deployments

### Fixed
- Database migration system now prevents schema mismatch issues
- Migration tracking persists across container restarts

## [2.5.1] - 2025-11-22

### Security
- **CRITICAL: Fixed default authentication mode**
  - Changed default `auth_mode` from `none` to `local` to require authentication by default
  - Previously, all endpoints were publicly accessible out-of-the-box until manually configured
  - New instances now require authentication immediately after first admin setup

- **CRITICAL: Fixed rate limiting enforcement**
  - Wired up SlowAPI middleware to actually enforce rate limits
  - Previously, rate limit decorators were no-ops due to missing middleware
  - Auth endpoints now properly rate-limited at 5 requests/minute to prevent brute-force attacks
  - Upload endpoints now properly rate-limited at 20 requests/minute to prevent DoS
  - Default global rate limit of 200 requests/minute now enforced

- **CRITICAL: Fixed open user registration**
  - Registration endpoint now restricted to first user only
  - After first admin is created, public registration is disabled
  - Added new admin-only `/api/auth/users` POST endpoint for admins to create accounts
  - New users created by admins default to inactive and non-admin status
  - Prevents unauthorized account creation on public instances

### Changed
- User registration flow: Only first user can self-register (becomes admin)
- Subsequent users must be created by administrators through user management UI
- New users require admin activation before they can log in

## [2.5.0] - 2025-11-22

### Added
- **Zod + React-Hook-Form Integration**
  - Implemented declarative form validation using Zod v4 schemas
  - Created reusable schema infrastructure in `/frontend/src/schemas/`
    - `shared.ts`: Common validators (mileage, currency, dates, etc.)
    - `auth.ts`: Authentication forms with password strength validation
    - `fuel.ts`: Fuel record validation
    - `service.ts`: Service record validation with type enum
    - `reminder.ts`: Conditional validation (date OR mileage required)
  - Added `FormError` component for field-level error display
  - Migrated Register and Login forms to use react-hook-form with zodResolver
  - Real-time validation with field-specific error messages
  - Password strength indicator in registration form

### Changed
- **Dependency Updates**
  - Updated zod: 3.24.0 → 4.1.12
  - Updated @hookform/resolvers: 3.9.0 → 5.2.2
  - Updated react-hook-form: 7.54.0 → 7.61.1
  - Updated axios: 1.7.0 → 1.13.2
  - Updated lucide-react: 0.553.0 → 0.554.0
  - Updated @types/react: 19.0.6 → 19.2.6
  - Updated @types/react-big-calendar: 1.8.12 → 1.16.3
  - Updated @types/react-dom: 19.0.2 → 19.2.3
  - Updated @typescript-eslint packages: 8.46.4 → 8.47.0
  - Updated vite: 7.2.2 → 7.2.4

### Fixed
- **Critical: Password Validation Mismatch**
  - Fixed frontend password validation to match backend requirements
  - Frontend now validates: uppercase, lowercase, digit, special character (!@#$...)
  - Previously only checked length ≥ 8, causing confusing backend rejection errors
  - Users now get immediate, clear feedback about password requirements

## [2.4.0] - 2025-11-21

### Added
- **Unified Document Scanner with Multi-Provider Insurance Support**
  - Consolidated PDF/image scanning architecture for all document types
  - Insurance documents now use same OCR engine as window stickers (PaddleOCR + Tesseract)
  - Auto-detection of insurance providers from document content
  - Provider-specific parsers: Progressive, State Farm, GEICO, Allstate
  - Generic fallback parser for unknown providers
  - Image upload support for insurance documents (jpg, png) in addition to PDF
  - New `/api/insurance/parsers` endpoint to list available parsers and OCR status
  - New `/api/vehicles/{vin}/insurance/test-parse` endpoint for debugging extraction
  - Confidence scoring (0-100%) for insurance extraction
  - Per-field confidence levels (high/medium/low)
  - Optional `provider` query parameter to hint parser selection

- **Window Sticker OCR Display Enhancement**
  - Added display of all OCR-extracted fields that were previously stored but not shown
  - New Standard Equipment card (collapsible) showing categorized standard features
  - New Optional Equipment card (collapsible) with pricing from `window_sticker_options_detail`
  - New Packages card showing package groupings with prices
  - OCR metadata display (parser used, confidence score, VIN verification)
  - Drivetrain field now displayed in Powertrain card

### Removed
- **pdfplumber dependency**
  - Removed unused pdfplumber library (PyMuPDF handles all PDF operations)
  - Reduces container size and maintenance burden

### Fixed
- **Window Sticker Data Display Gap**
  - Fixed 8 OCR-extracted fields not being rendered in frontend despite being stored in database
  - Fields now displayed: `standard_equipment`, `optional_equipment`, `window_sticker_options_detail`, `window_sticker_packages`, `sticker_drivetrain`, `window_sticker_parser_used`, `window_sticker_confidence_score`, `window_sticker_extracted_vin`
- **Stellantis OCR Parser Fixes**
  - Fixed environmental ratings extraction (GHG/Smog) - now correctly identifies actual ratings vs scale markers
  - Fixed equipment categorization - optional package items no longer appear under standard equipment
  - Fixed confidence score display (was showing 9500% instead of 95%)

## [2.3.1] - 2025-11-19

### Changed
- **Frontend JWT Authentication Migration**
  - Migrated 35 components from direct `fetch()` calls to centralized axios API client
  - All API requests now automatically include `Authorization: Bearer <token>` header
  - Consistent error handling with automatic logout/redirect on 401 errors
  - Improved type safety and code maintainability

### Fixed
- **Authentication consistency**
  - Eliminated "No credentials provided" errors from components bypassing auth
  - Fixed JWT token not being sent with dashboard, settings, form, and page requests
  - Corrected authentication flow in backup/restore operations
  - Fixed file upload/download endpoints to properly use axios with FormData and blob responses
  - Fixed vehicle import/export JSON functionality

### Technical Details
- Updated components (35 total):
  - Pages: Dashboard, Register, VehicleDetail, VehicleEdit
  - Settings tabs: System, Files, Integrations, Notifications, Backup, AddressBook
  - Forms: ServiceRecord, TollTag, TollTransaction, TaxRecord, SpotRental
  - Uploads: PhotoUpload, WindowStickerUpload
  - Lists: TollTagList, TollTransactionList, TaxRecordList, SpotRentalList
  - Tabs: TollsTab
  - Utilities: AddressBookSelect, AddressBookAutocomplete, ReportsPanel, ProtectedRoute
  - Hooks: useAppVersion
- All file downloads now use `responseType: 'blob'` with axios
- FormData uploads work seamlessly without additional configuration
- Updated fallback version in useAppVersion to 2.3.1

## [2.3.0] - 2025-11-15

### Added
- **Propane tracking for fifth wheel vehicles**
  - Added `propane_gallons` field to fuel records (Numeric 8,3 precision)
  - New propane input field in fuel record form
  - Propane column in fuel record list view
  - Automatic database migration on startup
  - Input validation (0-999.999 gallons, 3 decimal places)
- **Security improvements** (10 major fixes)
  - Path traversal protection for document uploads
  - VIN pattern validation (17-character alphanumeric)
  - SQL injection prevention via parameterized queries
  - MIME type validation for file uploads (PDF, images)
  - File size limits (10MB for images, 50MB for PDFs)
  - Password length limits (72 bytes for bcrypt compatibility)
  - Email format validation (max 254 characters)
  - User input sanitization across all endpoints
  - Rate limiting headers exposed in CORS configuration
  - Comprehensive error handling with proper HTTP status codes

### Fixed
- **Critical:** Fixed fifth wheel fuel tab access
  - Corrected boolean operator precedence in vehicle type check
  - Fifth wheels can now properly access fuel tracking features
- **Security:** Prevented path traversal in document downloads
  - Added strict filename validation
  - Restricted access to user-owned documents only
- **Security:** Added MIME type validation for uploads
  - Prevents execution of malicious files
  - Validates against allowed types (PDF, JPG, PNG, HEIC, etc.)
- **Security:** Implemented file size limits
  - Images: 10MB maximum
  - PDFs: 50MB maximum
  - Prevents DoS attacks via large file uploads
- Input validation edge cases across multiple endpoints
  - Maintenance records: validated mileage, date ranges
  - Fuel records: validated amounts, prices, odometer readings
  - Documents: validated descriptions, file metadata
  - Settings: validated configuration values

### Changed
- Updated version to 2.3.0 (MINOR bump for propane feature)
- Enhanced fuel record form layout (3-column grid)
- Improved About page organization and statistics

---

## [2.2.1] - 2025-11-15

### Fixed
- **Critical:** Removed non-functional token refresh logic
  - Eliminated dead code calling non-existent `/api/auth/refresh` endpoint
  - Simplified authentication flow
  - Reduced unnecessary API calls
- **Critical:** Fixed React hooks compliance violations
  - Added proper `useCallback` wrappers in AuthContext
  - Fixed PhotoGallery dependencies
  - Corrected Calendar.tsx hook dependencies
  - Removed all `eslint-disable` comments for hooks
- Removed 11 production console.log statements
  - Kept only PWA-related debug logs
  - Cleaner console output

### Performance
- **Added React.memo to 17 expensive components**
  - VehicleCard, PhotoGallery, ReminderCard, MaintenanceRecordItem
  - DocumentCard, FuelCard, FuelRecordList, MaintenanceRecordList
  - DocumentList, ReminderList, VehicleList, TabContent components
  - Analytics charts and reports components
  - Reduces unnecessary re-renders
  - Improved list/grid rendering performance
- Optimized component re-rendering patterns

### Improved
- **Code quality** - Better React patterns and hooks compliance
- **Developer experience** - No more lint warnings
- **Production logs** - Reduced noise, better signal

---

## [2.2.0] - 2025-11-15

### Changed
- **MAJOR:** Migrated from Uvicorn to Granian ASGI server
  - **+11% requests/sec** (45,000 → 50,000)
  - **-25% memory usage** (20MB → 15MB per worker)
  - More consistent latency (2.8x max/avg vs 6.8x)
  - Single worker mode for APScheduler compatibility
- **MAJOR:** Removed deprecated libraries
  - Removed moment.js (~232KB), replaced with date-fns (~78KB) - **-154KB**
  - Removed unused chart.js and react-chartjs-2 - **-200KB**
  - Total bundle savings: **~350KB**
- **MAJOR:** Implemented frontend code splitting
  - Route-based lazy loading for all pages
  - Manual chunk configuration (react-vendor, charts, calendar, ui, forms, utils)
  - **-78% initial bundle size** (~900KB → ~200KB)
  - **-60% time to interactive** (~2.5s → <1s)
- **MAJOR:** Migrated to @vitejs/plugin-react-swc
  - Faster builds using SWC instead of Babel
  - Better development experience
- Fixed Tailwind v4 PostCSS configuration
  - Created `postcss.config.js` with @tailwindcss/postcss plugin
  - Added autoprefixer support
  - Simplified tailwind.config.js (theme moved to CSS)

### Added
- Created `pyproject.toml` for modern Python packaging
  - Version management in single source of truth
  - Dev dependencies separated (pytest, ruff)
  - Better tooling support
- **Health check logging filter**
  - Suppresses Docker health check logs from access logger
  - Reduces log noise while preserving API request visibility
  - Applied to Granian access logger

### Security
- **bcrypt v5.0 password validation**
  - Added password length checks (max 72 bytes)
  - Prevents silent truncation vulnerability
  - Returns clear error for invalid passwords

### Updated
- **Backend dependencies:**
  - FastAPI: 0.121.0 → 0.121.1
  - APScheduler: 3.10.4 → 3.11.1
  - Pydantic: 2.12.0 → 2.12.3
  - Pillow: 11.0.0 → 12.0.0 (Python 3.14 support)
  - Added Granian: 2.5.7
- **Frontend dependencies:**
  - lucide-react: 0.468.0 → 0.553.0
  - react-router-dom: 7.1.1 → 7.9.6
  - recharts: 3.3.0 → 3.4.1
  - TypeScript: 5.6.2 → 5.9.3
  - @types/react: 19.0.0 → 19.0.6
  - @types/react-dom: 19.0.0 → 19.0.2
  - Added date-fns: 4.1.0
  - Added @tailwindcss/postcss: 4.1.17
  - Added autoprefixer: 10.4.20

---

## Earlier Versions

- **v2.1.0:** Authentication UI redesign, dependency updates (Tailwind v4, Vite 7), security improvements, zero-config
- **v2.0.0:** Backup system, service consolidation, enhanced features
- **v1.x:** Initial development phases (7 major phases + 12 feature phases)

---
