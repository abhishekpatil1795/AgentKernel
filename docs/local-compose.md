# Local PostgreSQL Compose stack

`docker compose up --build -d` starts PostgreSQL, the API, worker, reconciler, a daily `pg_dump` job, Prometheus, and Alertmanager. The host exposes the application and observability UIs only on loopback; PostgreSQL remains inside the Compose network. Default credentials are for local development only.

Backups are stored in the `backups` volume and older dumps are removed after seven days. Verify a restore before relying on this setup:

```sh
docker compose exec -T backup sh -c "pg_dump -Fc -h postgres -U agentkernel agentkernel > /backups/manual.dump"
docker compose exec backup createdb -h postgres -U agentkernel agentkernel_restore_check
docker compose exec backup pg_restore -h postgres -U agentkernel -d agentkernel_restore_check /backups/manual.dump
docker compose exec backup dropdb -h postgres -U agentkernel agentkernel_restore_check
docker compose exec backup rm /backups/manual.dump
```

Prometheus scrapes `/metrics`; the local alert rule notifies Alertmanager when the API target is unavailable, and Alertmanager posts a short alert-name summary to the loopback API log. This is a developer stack, not a production hardening or backup-retention recommendation.

API-key requests are counted in PostgreSQL by minute, so separate API instances share the 120-request limit. Each API key's bucket stores only its SHA-256 digest, the active minute, and a count. This is a per-key limit, not a general abuse or DDoS control.
