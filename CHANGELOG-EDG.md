# EDG 1.2.0 - Experimental real-time cloud push (candidate)

- Opt-in options flow for native Tuya Message Service. Share one production subscription per project in HA; filter events to configured devices. Do not share that subscription with other consumers. Default stays REST polling. New pinned runtime dependency `pulsar-client==3.13.0`; use HA's existing `cryptography` for AES-GCM. Native consumer is read-only, with strict TLS certificate/hostname checks and reconnect backoff. Native connection remains unverified.
- Verify documented envelope signature and GCM tag, accept only IoT Core `devicePropertyMessage` / `deviceOnline` / `deviceOffline`. Reject stale, future, malformed, conflicting and unrelated reports. Legacy duplicates are ignored; equal motor reports are deduplicated. Never generate commands from events. Do not publish raw diagnostic logs.
- Enable low-frequency REST resynchronization (one hour) only after a valid fresh motor report on the current push connection; otherwise keep the 30-second fallback. After a successful command in healthy push mode, a single delayed safety read is planned if the expected motor confirmation sequence is absent. Preserve the 1.1.2 adaptive reads in fallback. No inferred lock from auto-lock settings. Connection and last accepted motor event diagnostics are exposed.
- 132 tests passed locally on Python 3.13.5, including 25 new tests. Crypto tests used cryptography 46.0.4; CI without cryptography skips five tests. Native Pulsar not installed here; transport options mocked. No live HA/HACS, broker, real lock, dependency installation or Python 3.14 tests. No remote commits. Keep as prerelease. See `docs/PUSH-1.2.0.md` for production rules, compatibility, security tradeoffs and rollback.

---

# EDG 1.1.2 — State persistence and diagnostics (candidate)

- Remove the 300-second expiry of valid timestamped shadow reports. Tuya may return the same report when the device is idle. Display the last reported state while reads succeed and remain consistent, including at startup; never infer locked from automatic locking. The report can be arbitrarily old and cannot establish current physical position or device online status.
- Keep strict timestamp validation, reject future, missing, contradictory and out-of-order reports. A new operating attempt invalidates the previously observed report, even across a backwards host-clock adjustment in the current process. Accept reports newer than the attempt start even if they precede the HTTP acceptance response. Host clock synchronization remains important. No command retries or endpoint/payload changes.
- Clear displayed state on the first failed read; an already available entity becomes unavailable at three consecutive read failures. Any successful read resets the counter; a usable report is required for locked/unlocked. Startup without a successful read stays unavailable; command transport failure still causes immediate unavailability. No change to 30-second fixed polling or adaptive auto-lock reads.
- Expose diagnostic attributes `last_successful_read`, `last_reported_state`, `last_reported_at`, `consecutive_read_failures`, `last_read_status`; update them on scheduled reads as well. Log exception class and numeric Tuya status codes only for the updated paths, not raw payloads or identifiers.
- 107 offline unittest tests passed with Python 3.13.5, including eight additional tests for idle reports, clock rollback, command response timing, read failure threshold and diagnostic recovery. No live HA/HACS/Tuya, physical lock, hosted CI or Python 3.14 validation. Keep as release candidate. No runtime dependencies or configuration migration.

---

# EDG 1.1.1 — Auto-lock-aware adaptive reads (candidate)

- Reduce nominal ordinary polling from 60 to 30 seconds. This is a fixed interval; no options-flow or configuration migration is introduced. One GET per ordinary update would mean 2,880 requests/day per entity (86,400 per 30 days), excluding additional GETs, token refresh, commands and fallback paths.
- After an accepted unlock, schedule read-only checks at nominal 1, 3 and 7 seconds and at the configured device auto-lock delay plus 1, 4 and 10 seconds. Sort and deduplicate, at most six reads. Always keep a check at or after the expected auto-lock window, even if an earlier read reports locked or the auto-lock flag is missing. Once at or after that window, stop if a usable locked report arrives; otherwise exhaust the budget. Device delay is read at setup (fallback 3 seconds), not inferred physical state. After accepted lock, check at nominal 1, 3, 7 and 15 seconds, stopping on a usable locked report. These are minimum nominal offsets after command acceptance: request time and scheduling can increase delay.
- Keep strict timestamp validation, cancellation across command generations, command overlap rejection and no optimistic state from 1.1.0. No automatic closing or reopening; the device controls auto-lock. No changes to API endpoints or command payloads. An external unlock/relock shorter than polling can be missed; the shadow API can also omit intermediate reports. The earlier-than-acceptance report filter and five-minute freshness policy remain unchanged.
- Python 3.13.5: 99 offline unittest tests passed (8 additional compared with 1.1.0). No live HA/HACS/Tuya, physical lock, hosted CI, or Python 3.14 tests. Check real quota, physical behavior and cloud latency before stable release. No new runtime dependencies, configuration migration or remote GitHub changes.

---

# EDG 1.1.0 — release candidate

- Require explicit Boolean `success` and `result` for lock/unlock acceptance; an ambiguous success never triggers another command. This is intentionally stricter than 1.0.6 and may affect nonconforming models.
- Reject out-of-order motor reports and contradictory same-timestamp reports until a newer valid report arrives. The tracking is per client and in-memory only, not a persistent or independent physical state check.
- Serialize token refreshes per API client; reject malformed header tokens and malformed shadow error codes. Optional auto-lock timing read failures no longer prevent the entity from being added.
- Move unpinned HACS and hassfest workflow examples outside the executable workflow directory. Official wrappers still use mutable container image tags. The remaining automatic workflow uses verified full commit references for checkout and setup-python. Transitive reproducibility is not established.
- Add Italian publishing, HACS commissioning and rollback guide; add ten regression/packaging tests. Python 3.13.5: 91 offline tests passed. No live HA, HACS, Tuya, lock, hosted CI or Python 3.14 validation. Keep this release a candidate until all commissioning gates are met.

# EDG 1.0.6 — CI and API defensive validation (candidate)

## Changes

- Automatic tests use standard-library unittest, not an unpinned pip install. Pin checkout to v4.4.0 and setup-python to v5.6.0 using the full commit SHA shown in their official release commit pages. Disable checkout credential persistence, use read-only permissions, bound jobs and configure weekly Dependabot proposals. Review proposals before merging. These are selected compatible versions, not a claim that they are the latest or fully audited.
- HACS and hassfest still reference upstream branches: their full SHAs could not be retrieved. Both are now manual only, with minimal permissions and time limits. Review and pin them before running or restoring automatic triggers. Transitive actions, container images and runner/Python distributions are not fully pinned. Do not claim reproducible CI or supply-chain certification.
- Add a security reporting policy and ignore common local secret/backup files (not a substitute for secret scanning or rotating leaked credentials).
- Validate device IDs before inserting them into an API path; permit only ASCII letters/digits, underscore and hyphen (1–128 characters). Bound discovery to 100 pages, reject repeated or invalid cursors, encode query values, deduplicate devices and skip malformed device entries.
- Require explicit Boolean remote-unlock confirmation at setup, handle connection errors and reject selection of undiscovered devices. Some previously accepted configurations may fail setup if Tuya cannot verify the setting. Existing entries are not migrated or revalidated automatically.
- Reject malformed tickets; treat malformed auto-lock and conflicting shadow reports conservatively. Restrict alternate unlock endpoint to the exact legacy unsupported-device message, preserving compatibility for those models but not treating the message as proof of physical movement. Other API failures never trigger fallback. Do not retry uncertain commands automatically.

## Validation and limitations

- Python 3.13.5: 81 tests passed with both unittest and pytest; pytest reports 28 additional subtests. 14 new regression tests compared with 1.0.5. Local YAML parsing and source compilation only; no GitHub-hosted CI, Python 3.14, real Home Assistant/HACS, live Tuya or physical lock test. The setup flow changes were reviewed statically, not tested against Home Assistant.
- The 1.0.5 state limitations remain, including cloud freshness, quota, process-local timestamps and no independent proof of bolt position. The device identifier policy and cursor encoding need confirmation against actual devices. Credentials remain in HA storage. No new runtime dependencies, integration domain change or configuration migration. No remote commits or releases were created.
- Before stable release, verify CI and pin remaining validators, test installation and real device behavior in a controlled environment, and verify limits and permissions. Do not use the cloud entity as sole evidence for an alarm or primary entry lock.

---

# EDG 1.0.5 — Conservative lock state and command coordination (candidate)

Based on the EDG 1.0.4 candidate. No new runtime dependencies or configuration migration.

## Changes

- Never infer a physical lock state from automatic_lock, an untimestamped status, or command acceptance. Require a Boolean motor report from the shadow API with a timestamp at most 300 seconds old, not in the future, and strictly after the last in-process command attempt/acceptance. This applies at startup too. Keep the host clock synchronized.
- Set unknown immediately after both commands; cloud read failures clear state and mark the entity unavailable. Successful reads without a usable report are unknown but available. Poll approximately every 60 seconds; retain bounded post-command read-only retries.
- Reject concurrent commands on the same entity; never queue them within the integration. Serialize reads and invalidate stale results/callbacks across command generations or removal. Surface explicit command refusal and clear flags even on cancellation. Record the attempt before sending each operating POST, including uncertain transport outcomes. Contradictory success/false results do not trigger alternate unlock.
- Validate auto-lock delay before scheduling. Keep the integration domain, entity IDs, config entry format and MIT license.

## Validation and limitations

- Offline regression tests under Python 3.13.5: 67 tests passed, including 19 additional subtest cases reported by pytest. Existing tests asserting optimistic state were changed to assert the new conservative behavior; new tests cover concurrency, stale/future/missing timestamps, command failure and cancellation, and entity removal.
- No physical lock, real Tuya credentials, live cloud call, full Home Assistant/HACS runtime, or Python 3.14 test was used. A recent report is not independent proof of physical position. The five-minute cutoff is a conservative policy decision, not a Tuya guarantee; devices reporting only on changes can become unknown even while locked. Polling may use about 1,440 or more requests per day per entity. Validate quota and compatibility.
- Overlap rejection is per entity and only while a command is running. It does not prevent later sequential commands, external commands, or queued actions outside this integration. The original fallback on an API envelope reporting failure still exists. Do not automatically retry uncertain actions. Command timestamps are in-memory and reset on restart. The existing remote-unlock configuration check, storage of credentials, and GitHub workflow pinning still need review.
- Test on a controlled device, not a primary entrance; keep a mechanical means of access and do not use cloud state as sole alarm evidence.

---

# EDG 1.0.4 — HTTP hardening (candidate, not a production release)

Base: upstream 1.0.3, source archive commit `1782a5c701eeeaa828c0e6d4731295ece9a83413`.

## Changes

- Use the Access Secret only as the HMAC signing key; omit the raw secret from token request headers.
- Shared HTTP transport: 15-second total timeout per request, redirects disabled, environment proxy discovery disabled, default TLS certificate verification retained.
- Reject non-2xx HTTP status, malformed JSON envelopes and invalid token data. Normalize transport failures without echoing response content. No alternate unlock endpoint on transport exceptions; existing fallback after explicit API failure is unchanged.
- Avoid logging arbitrary Tuya error messages and replace API success logs with command-acceptance wording. Other logs can still contain device metadata.
- Mask the Access Secret in the Home Assistant setup form (not encryption at rest).
- On transport failure during a lock/unlock command, clear the busy flag, invalidate the state and schedule a read-only verification; propagate the error.
- Update fork URLs and codeowner; retain integration domain, entity IDs, config entry version and original MIT license. No new runtime dependencies.

## Validation

Python 3.13.5: 54 tests passed (43 original + 11 additional, including parameterized subtests). Python source compilation passed. HTTP tests use mocks; the existing Home Assistant and aiohttp stubs do not exercise a live integration. No network requests or physical lock commands were sent. No full Home Assistant/HACS validation was performed. Python 3.14 not tested locally.

## Known limitations / follow-up

- Existing state inference from automatic_lock, lack of polling, and optimistic unlock state remain. Never use the entity as sole evidence that the physical bolt is locked.
- Credentials still reside in Home Assistant configuration storage. The password selector masks display only.
- Existing remote-unlock check assumes enabled on an explicit unsuccessful API response; existing unlock fallback after API rejection remains broad. Neither was redesigned in this change.
- Command serialization and strict device response validation, pagination limits, configuration-flow recovery and pinning GitHub Actions to audited commit SHAs are follow-up work.
- Confirm compatibility with your actual Home Assistant version, Tuya project and device in a controlled environment before installing on a primary entrance. A cloud response is not proof of physical movement.

## Install / rollback

Review the Git diff, apply to a new branch, run CI and back up Home Assistant before any test installation. Do not install the original and the fork simultaneously (same integration domain). Roll back by restoring the prior integration files and restarting Home Assistant if needed. No config migration is required by this change.
