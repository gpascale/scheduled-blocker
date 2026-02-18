# dns-block-scheduler

`dns-block-scheduler` enforces scheduled DNS domain blocking through the Technitium DNS Server HTTP API.

It reads config from files, computes whether the policy window is `ACTIVE` or `INACTIVE`, and reconciles Technitium state idempotently.

## Behavior

- `ACTIVE`: bypass list is set to `universe_client_ips - client_ips` so only configured client IPs are blocked.
- `INACTIVE`: bypass list is set to `universe_client_ips` so managed clients are not blocked.
- Domain block entries are written to `domains_block_file_path` from `policy.yaml`.
- If the domain file changes, the scheduler calls Technitium `forceUpdateBlockLists`.
- If reload is unavailable/fails, the scheduler logs a warning and relies on Technitium's own block-list update cadence (`blockListUpdateIntervalHours`, default 24h in Technitium docs).

## Files

- `config.yaml` (must be mode `0600`)
- `policy.yaml` (must be mode `0644`)

## config.yaml

```yaml
technitium_base_url: "http://127.0.0.1:5380"
technitium_api_token: "REPLACE_ME"
request_timeout_ms: 5000
poll_interval_seconds: 30
# optional; omit to log to stdout
log_path: "/var/log/dns-block-scheduler/scheduler.log"
domains_block_file_path: "/var/lib/dns-block-scheduler/domains_block.txt"
```

## policy.yaml

```yaml
schedule:
  days: [mon, tue, wed, thu, fri]
  start: "21:00"
  end: "06:30"

client_ips:
  - "192.168.1.20"
  - "192.168.1.21"
  # CIDR is also accepted
  - "192.168.20.64/30"

universe_client_ips:
  - "192.168.1.0/24"
  - "192.168.20.0/24"

# apex domains; lowercase normalization + dedupe applied
# one domain per list entry
domains:
  - "example.com"
  - "example.org"
```

`client_ips` and `universe_client_ips` accept IPv4 addresses and IPv4 CIDR ranges.
For CIDR ranges narrower than `/31`, the scheduler expands host addresses only (network and broadcast are excluded).

## Local Dev Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

Single cycle:

```bash
python3 dns_block_scheduler.py --config /etc/dns-block-scheduler/config.yaml --policy /etc/dns-block-scheduler/policy.yaml --once
```

Daemon loop:

```bash
python3 dns_block_scheduler.py --config /etc/dns-block-scheduler/config.yaml --policy /etc/dns-block-scheduler/policy.yaml
```

## Technitium CLI

Use `cli.py` for direct introspection/manual API actions without running the scheduler loop.

Global options:

- `--config` (default `config.yaml`)
- `--base-url` (optional override)
- `--token` (optional override)
- `--timeout-ms` (optional override)

Resolution order is: config file values first, then explicit CLI overrides.

Commands:

- `health`
  - success: `{\"ok\": true, \"base_url\": \"...\", \"authenticated\": true}`
  - error: `{\"ok\": false, \"error\": \"...\", \"base_url\": \"...\"}` with exit code `1`
- `get-state`
  - `{\"enable_blocking\": true, \"bypass_ips\": [\"...\"], \"bypass_count\": 1}`
- `set-bypass --ip <IPv4|CIDR> [--ip ...]`
  - `{\"applied\": true, \"bypass_ips\": [\"...\"], \"bypass_count\": 3}`
- `reload-blocklists`
  - `{\"reloaded\": true}`

Examples:

```bash
python3 cli.py --config /etc/dns-block-scheduler/config.yaml health
python3 cli.py --config /etc/dns-block-scheduler/config.yaml get-state
python3 cli.py --config /etc/dns-block-scheduler/config.yaml set-bypass --ip 192.168.1.20 --ip 192.168.20.0/24
python3 cli.py --config /etc/dns-block-scheduler/config.yaml reload-blocklists
```

## Production Deploy (Docker, Technitium Host)

Canonical runtime layout:

- App code: `/opt/dns-block-scheduler`
- Config: `/etc/dns-block-scheduler/config.yaml`, `/etc/dns-block-scheduler/policy.yaml`
- Domain output: `/var/lib/dns-block-scheduler/domains_block.txt`
- Logs: `/var/log/dns-block-scheduler/scheduler.log`

Prerequisites:

- Docker engine running on host
- Docker Compose available (`docker compose` plugin or `docker-compose`)

First-time install (idempotent):

```bash
sudo bash scripts/install.sh
```

In-place update:

```bash
sudo bash scripts/update.sh
```

Post-deploy verification:

```bash
sudo bash scripts/verify.sh
```

Makefile helpers:

```bash
make deploy-install
make deploy-update
make deploy-verify
make deploy-logs
```

Container operations:

```bash
sudo docker compose -f /opt/dns-block-scheduler/deploy/docker-compose.yaml ps
sudo docker compose -f /opt/dns-block-scheduler/deploy/docker-compose.yaml logs -f dns-block-scheduler
sudo docker compose -f /opt/dns-block-scheduler/deploy/docker-compose.yaml restart dns-block-scheduler
```

## Technitium Wiring Requirements

1. Add `/var/lib/dns-block-scheduler/domains_block.txt` as a local block list source in Technitium.
2. Keep Technitium blocking enabled.
3. Validate scheduler-controlled bypass state:
   - `sudo docker compose -f /opt/dns-block-scheduler/deploy/docker-compose.yaml exec -T dns-block-scheduler python cli.py --config /etc/dns-block-scheduler/config.yaml get-state`
4. Validate DNS enforcement from a client against Technitium DNS directly:
   - `nslookup reddit.com <technitium_dns_ip>`
   - `nslookup www.reddit.com <technitium_dns_ip>`

## Logging

On each applied change, logs include:

- timestamp
- `ACTIVE` / `INACTIVE`
- bypass IP count
- domain count
- bypass API status
- reload API status

Token values are never logged.
