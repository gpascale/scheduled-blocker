# Implementation Plan: `dns-block-scheduler` (Technitium Scheduled DNS Blocking)

## Summary
Build a Python service that polls config files, computes schedule state (`ACTIVE`/`INACTIVE`), and enforces Technitium blocking behavior by controlling the Blocking Bypass List plus domain block list file reload behavior.
The service is deterministic and idempotent: it updates Technitium only on state transition or drift.

## Scope and Decisions Locked
- Canonical policy file format: `policy.yaml` only.
- Time basis: server local timezone.
- Bypass list ownership: scheduler fully owns and overwrites the full list.
- Reload API failure behavior: warn and continue (rely on Technitium cadence).
- File permission enforcement: strict fail on mismatch.
- Python dependencies: `PyYAML` + `requests`.
- Technitium compatibility target: current installed version only.

## Project Structure
1. `dns_block_scheduler.py`
Single executable script with clear module-style sections:
- config/policy parsing + validation
- schedule evaluation
- desired-state computation
- Technitium client
- reconcile loop
- logging/bootstrap/CLI

2. `requirements.txt`
- `PyYAML`
- `requests`

3. `dns-block-scheduler.service`
- systemd unit for long-running poll loop.

4. `README.md`
- config schema
- policy schema
- install/run instructions
- logging behavior
- known fallback behavior for reload endpoint.

## Public Interfaces and Types
1. `config.yaml` schema (public, stable)
- `technitium_base_url: str`
- `technitium_api_token: str`
- `request_timeout_ms: int = 5000`
- `poll_interval_seconds: int = 30`
- `log_path: str | null` (stdout when omitted)
- `domains_block_file_path: str` (explicitly added; required)

2. `policy.yaml` schema (public, stable)
- `schedule.days: [mon..sun]`
- `schedule.start: "HH:MM"`
- `schedule.end: "HH:MM"` (exclusive)
- `client_ips: [IPv4]`
- `universe_client_ips: [IPv4]`
- `domains: [domain]`

3. Internal data model
- `Config`
- `Policy`
- `ScheduleWindow`
- `DesiredState(active: bool, bypass_ips: list[str], domains: list[str])`

## Core Logic
1. Validation on each poll
- Parse YAML files each cycle.
- Enforce file mode checks:
  - `config.yaml` must be `0600`
  - `policy.yaml` must be `0644`
- Validate:
  - IPv4 format
  - `client_ips ⊆ universe_client_ips`
  - domain format (normalized lowercase, deduped)
  - schedule day tokens valid
  - `start == end` is invalid (explicit config error).

2. Schedule evaluation (local time)
- Non-overnight (`start < end`): active when today is in `days` and `start <= now < end`.
- Overnight (`end < start`): active when:
  - today is in `days` and `now >= start`, or
  - yesterday is in `days` and `now < end`.
- End is always exclusive.

3. Desired bypass list
- `ACTIVE`: `sorted(universe_client_ips - client_ips)`
- `INACTIVE`: `sorted(universe_client_ips)`

4. Domain file handling
- Always compute normalized domain text content from `policy.yaml`.
- Write `domains_block_file_path` only if content changed.
- Reload block lists via Technitium API when file changed.
- If reload endpoint unavailable/fails: log warning and continue.

5. Drift and idempotency
- Each cycle fetch current Technitium bypass list.
- Compare remote bypass list vs desired.
- Compare on-disk domain file vs desired domain content.
- Apply only when mismatch exists.

6. Technitium API adapter
- Methods:
  - `get_blocking_bypass_list()`
  - `set_blocking_bypass_list(list[str])`
  - `reload_block_lists_if_supported()`
- Auth via token from config.
- Timeout from `request_timeout_ms`.
- Never log token.

## Runtime and Service Behavior
1. Main loop
- Poll every `poll_interval_seconds`.
- On each cycle: load -> validate -> compute -> reconcile -> sleep.
- Fail-fast only on config/policy schema/permission errors (log and retry next cycle, no partial apply).

2. Logging
- On each applied change, log:
  - timestamp
  - state (`ACTIVE`/`INACTIVE`)
  - bypass IP count
  - domain count
  - API operation success/failure
- Log drift detection events and config errors.
- No secret/token output.

3. systemd unit
- `Restart=always`, `RestartSec=5`
- `After=network-online.target`
- run as dedicated service user with access to config/policy/domain-file paths.

## Test Plan
1. Unit tests: schedule logic
- normal window same-day active/inactive boundaries
- overnight boundaries
- end-exclusive behavior
- invalid `start == end`.

2. Unit tests: validation
- bad file modes
- invalid IPv4/domain/day
- `client_ips` not subset of universe.

3. Unit tests: desired-state computation
- active/inactive bypass list exact sets
- dedupe/sort stability.

4. Unit tests: reconcile/idempotency
- no-op when remote and file already match
- update bypass only
- update domains only
- both update paths.

5. Unit tests: reload fallback
- reload endpoint missing/error logs warning but cycle remains successful.

6. Integration-style tests (mocked HTTP)
- startup cycle with ACTIVE and INACTIVE snapshots
- transient API failure retry behavior next poll.

## Rollout and Acceptance Checklist
1. Create example `config.yaml` and `policy.yaml`.
2. Run service in foreground once with short poll interval.
3. Verify logs for state transitions and no token leakage.
4. Verify Technitium bypass list matches expected set in ACTIVE and INACTIVE windows.
5. Verify domain file writes and reload warning fallback behavior.

## Assumptions and Defaults
- Technitium API endpoint signatures are taken from the currently installed server version.
- Scheduler is the only writer/owner of Technitium Blocking Bypass List.
- Local server timezone is the source of truth for scheduling.
- `domains_block_file_path` is writable by service user.
- No UniFi integration and no live API/config mutation outside file edits.
