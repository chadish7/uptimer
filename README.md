# uptimer
A website that tracks local connectivity uptime.

Pings 8.8.8.8, 1.1.1.1 and local hosts 192.168.1.1, .2, .20 and .200 every 5s from the server, stores results in SQLite, and serves a mobile-friendly UI
(1h to 1w views, 30-day heat strip, tap a day to see its outages and packet loss).

- `app/uptimer.py` collector + HTTP API + static UI (Python stdlib only)
- `deploy/deploy.sh` publishes to CloudPanel (`ssh cloudpanel`): creates the reverse-proxy site, Let's Encrypt cert, systemd service. Re-run for each release.

Live: https://uptime.cheridesigns.co.za/

Config via env vars: `UPTIMER_TARGETS`, `UPTIMER_INTERVAL`, `UPTIMER_RETENTION_DAYS`, `UPTIMER_PORT`.
Three or more consecutive lost pings count as an outage; fewer is shown as minor packet loss.
