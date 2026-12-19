# Admin panel and CDN HTTP origin

This fork preserves upstream protocol code and includes the flexible listener /
trusted-proxy configuration from K4NAgod/tproxy-server v0.2.1 (commit
63c9e9aa23996a0a9c49681afae2c598958b8f49), plus our read-only connection telemetry
and monitoring panel. It is a customized fork, not an unmodified v0.2.1 release.
The original upstream README and installation process remain available.

## Architecture

Direct: client HTTPS → Caddy → loopback relay → local MTProxy.
CDN: client HTTPS → CDN → HTTP Caddy origin → separate loopback relay → MTProxy.
**This configuration retains Caddy.** HTTP origin removes origin TLS only.
Origin HTTP exposes traffic to the origin network; use a trusted private path,
provider IP restriction, or HTTPS when needed. CDN public TLS must stay enabled.
`trusted_proxies` controls forwarded-header trust, not firewall authorization.
Do not trust arbitrary headers or set `0.0.0.0/0` merely to show client addresses.

## Source build and prerequisites

Linux/systemd, Go 1.20+, Python 3.11+, Caddy, and an existing working local MTProxy
are required. The relay offers an optional `-access-file` gate for a fixed inventory
of `default` plus `k01`–`k15`; `/access-usage` is read-only and served only on the
loopback admin listener. The panel writes active IDs atomically; relay admission
checks and revokes profiles within 250 ms. Backend secret provisioning remains
separate and must be configured to accept each provisioned profile. Never copy
production credentials into this repository.

```sh
go test ./...
go test -race ./...
go vet ./...
go build -trimpath -o tproxy-server ./cmd/tproxy-server
sudo install -m 0755 tproxy-server /usr/local/bin/tproxy-server
```

Create unprivileged `tproxy` and `tgmon` system users if absent. Install runtime
files from `monitor/` into `/opt/tgproxy-monitor` root-owned/readable. Create
`/var/lib/tgproxy-monitor` as tgmon:tgmon 0750 (the relay's `tgmon` supplementary group needs read/traverse access). Install the monitor unit, granting
its account read access only to the private Key inventory credential and write
access to its state directory. Provide `/etc/tgproxy-monitor/inventory.json` as
root-owned 0400 JSON mapping `k01`–`k15` to unique 32-character hex secrets; keep
it out of the repository and backups without encryption. The monitor writes the
initially empty `active` file atomically. Install relay template drop-ins with
`-access-file /var/lib/tgproxy-monitor/active` and read-only access to that directory.
Install monitor service from `deploy/admin/tgproxy-monitor.service`. Copy `monitor.env.example` to
`/etc/tgproxy-monitor/auth.env`, root-owned 0600, and replace hostnames.

The supplied relay template expects `tproxy-relay@direct.service` and
`tproxy-relay@cdn.service`. Install it in `/etc/systemd/system/`. Copy the direct
and CDN example configs into `/etc/tproxy-direct/config.json` and
`/etc/tproxy-cdn/config.json`, respectively. Provision private `profiles.json`
files (root 0400, loaded with systemd credentials) from `profiles.example.json`.
For each relay, provision a separate full profile file containing `default` and
all 15 inventory entries, using exactly the same secrets as the backend loader.
Do not enable a profile unless its secret is loaded by the MTProxy backend.
Provision each persistent 32-byte token key with `deploy/ensure-token-key.sh`;
its containing directory must be traversable by tproxy, config root:tproxy 0640,
and token key tproxy:tproxy 0400. Preserve token keys on upgrades.

Adapt paths/hostnames in the examples, validate configs with `-profiles-file`
and `-check`, validate Caddy, then daemon-reload and enable the two relay
instances and the monitor. Preserve the MTProxy backend firewall guard from the
upstream deployment. Never expose backend or admin ports to the Internet.

Examples use relay/admin pairs 8085/8086 and 8087/8088; monitor listens only on
127.0.0.1:8084. The monitor service unit-name environment values match the relay
template. Configure Caddy with `deploy/admin/Caddyfile.example`. Do not replace
an existing Caddyfile without merging its unrelated sites and taking a backup.

## First Google Authenticator enrollment

1. Set a random 64-lowercase-hex `TGMON_SETUP_TOKEN` in the private environment file,
   start monitor and verify it only listens on loopback.
2. Establish an SSH tunnel to its loopback port. Use a **local-only HTTPS** reverse
   proxy for enrollment with the configured exact HTTPS Origin. Pass the private
   setup header via that local proxy. The public Caddy example always strips it.
   Alternatively use a trusted loopback provisioning client against the real
   auth status/begin/confirm API with cookie, CSRF, Origin and setup-token headers.
3. Scan the returned local QR with Google Authenticator, confirm a real code,
   save the recovery codes privately, remove the setup token from the environment,
   and restart only the monitor. The live enrollment endpoint remains fail-closed.

Do not put the setup header in public Caddy configuration. Do not publish QR,
seed, cookies or recovery codes. TOTP is a single factor, not password + TOTP 2FA.

## CDN settings

Public hostname `cdn.example.com`, browser HTTPS, origin HTTP 80, origin address
an independent origin IP/hostname, Host `cdn.example.com`. Avoid setting origin
to the same CDN hostname (DNS loop). Enable WebSockets; bypass caching for all
proxy API and `/admin/*` including query strings, responses and Set-Cookie.
Disable HTML/JS rewriting and browser challenges on the proxy transport.
Permit required HTTP methods and WebSocket subprotocol headers. Validate origin
headers and long-connection timeouts against the actual provider.

Do not enable public HTTP administration: redirect browser HTTP to HTTPS at the
CDN edge while leaving the HTTP origin unchanged. Origin public access must be
restricted separately; plain HTTP origin is not safe across an untrusted network.

## Authentication-state migration

Use SQLite Connection.backup for auth/history/access databases while the old
monitor is running; copying a WAL database's main file alone is not safe. Install
private files owner tgmon 0600 inside a 0700 state directory. Preserve existing
owner, recovery and replay state; never reset enrollment to verify a migration.
Remove setup token. Missing/corrupt auth state fails closed. The new two hostnames
share one target DB, but the old host does not synchronize subsequent recovery
consumption, session state or replay counters. Disable the old admin entrance
when that separation is no longer acceptable. Historical samples from the old
host are old-host observations, not new-host traffic.

## Verification / rollback

Run Go/race/vet and Python suites. Check anonymous stats/connections/keys=401,
foreign Origin=403, no-store, cookie Secure/HttpOnly/SameSite, and no new setup.
Use a disposable isolated identity for automated login/UI tests, never the live
owner seed. Test real proxy sessions and both `/connections` ports, masked rows,
traffic counters, and long-lived WebSocket sessions. Restart one relay at a time;
active clients on that entrance reconnect. Keep original binary and service
configuration for rollback. Panel authentication and Key secrets must be unchanged.

The checked-in Python tests use disposable state. Production account login and
CDN/IP restrictions are operator acceptance, not implied by passing local tests.
