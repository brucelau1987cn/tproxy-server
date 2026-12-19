# TProxy administration and monitoring

Standard-library Python 3.11+ backend and local HTML/CSS/JS. Google Authenticator
uses TOTP, not Google OAuth. Both HTTPS hostnames can use `/admin/` on one backend.
Browser cookies remain host-only: log in separately on each hostname.

Features: independent direct/CDN metrics, observed daily traffic, history,
resource/service status, per-session connection details and masked CSV export.
`/connections` is a read-only relay admin endpoint, never a public endpoint.
Connection IDs are independent observation identifiers. Session IPs stay in memory.
A session is not a person; CDN peers must not be presented as real client IPs.

The deployed fork has no dynamic Key-management API. The Key button is disabled;
retained legacy KeyStore code/tests are not enabled in the supplied service.
No Key creation, disabling or per-Key accounting is promised.

See [deployment guide](../docs/ADMIN-CDN.md). Runtime state is not included.

Tests:
```sh
cd monitor
PYTHONPATH=.:tests python3 -m unittest discover -s tests -v
node --check web/app.js
node --check web/auth.js
```

`web/qr.js` bundles qrcode-generator, MIT licensed; its license header is retained.
