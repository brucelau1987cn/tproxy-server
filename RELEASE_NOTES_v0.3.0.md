# v0.3.0 — Dynamic Key management

## Added

- A loopback-admin-only `GET /access-usage` API reports profile enabled state, active sessions, and byte counters without exposing secrets or names.
- Optional `-access-file` support atomically polls a strict allowlist of `k01`–`k15` IDs. Disabled profiles cannot issue new sessions; in-flight sessions and pending bootstraps are revoked on disable; default remains protected.
- The Google Authenticator monitor is wired to an inventory credential and an atomic active-ID file. It can create, show, enable, disable, and account for the fixed Key inventory.
- Direct/CDN usage sampling now honors the configured admin ports (defaults 8086/8088).
- Systemd templates and deployment guidance include the relay gate and monitor inventory credential.

## Important deployment requirement

Before enabling a Key, provision the same secret in the direct and CDN relay profile files and in the MTProxy backend's secret loader. The relay's access file controls admission; it does not itself provision MTProxy secrets. Existing deployments without `-access-file` preserve their prior profile behavior.

## Validation

- `go test ./...`
- `go test -race ./...`
- `go vet ./...`
- Monitor Python unit suite: 66 tests
- JavaScript syntax check for `monitor/web/keys.js`
- Python bytecode compilation for monitor modules
