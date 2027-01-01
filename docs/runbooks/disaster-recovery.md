# Disaster recovery runbook

This runbook covers the local Docker Compose PostgreSQL deployment. It is not a
production backup design: dumps are unencrypted and live in the same Docker
host volume as the stack. A host or volume loss can destroy both the database
and its backups. Copy encrypted dumps off-host before using this design for
customer data.

## Recovery procedure

1. Stop API, worker, and reconciler writes while preserving the database and
   backup volumes: `docker compose stop api worker reconciler`.
2. Inspect available backups with `docker compose exec backup ls -lh /backups`.
   Choose the newest verified dump. If the backup container is unavailable,
   attach the existing `backups` volume to a one-off `postgres:16-alpine`
   container and inspect it without deleting the source volume.
3. Confirm the archive is readable:
   `docker compose exec backup pg_restore --list /backups/<dump-name>.dump`.
4. Restore to a new database first. Create it with `createdb -h postgres -U
   agentkernel agentkernel_restore`, restore with `pg_restore -h postgres -U
   agentkernel -d agentkernel_restore /backups/<dump-name>.dump`, then verify
   core tables and row counts with `psql`. Keep the original database intact
   until verification and application checks pass.
5. If the restored data is accepted, schedule a maintenance window, take a
   fresh dump of the current database, then replace the active database from
   the verified restore. Keep the old database until the API health check and
   tenant-scoped reads succeed. Do not point live traffic at an unverified
   restore.
6. Start services with `docker compose up -d api worker reconciler` and check
   `/api/v1/health/ready`, worker heartbeat, reconciler logs, and a read-only
   tenant-scoped request. Reconcile any EffectPlane intents left uncertain
   before enabling new money-moving work.
7. If credentials may have been exposed, rotate database, Stripe test/live,
   OIDC, and webhook secrets through their providers; revoke sessions and API
   keys as required. Never restore a dump into a production environment without
   first reviewing its contents and retention obligations.

## Backup cadence and limits

Compose writes a custom-format PostgreSQL dump every 24 hours and removes local
dumps older than seven days. This implies up to roughly 24 hours of data loss
before considering scheduling delays. There is no point-in-time recovery,
off-host copy, backup encryption, restore automation, or tested production
recovery target in this repository. Monitor backup completion and disk space;
the running container alone is not evidence of a valid backup.

## Restore drill evidence

On 2027-01-01, a fresh custom-format dump was written to the Compose backup
volume, restored to a newly created disposable PostgreSQL database, and checked
for tables. Command sequence:

```powershell
docker compose exec -T backup sh -c "pg_dump -Fc -h postgres -U agentkernel -d agentkernel > /backups/agentkernel-dr-test.dump && createdb -h postgres -U agentkernel agentkernel_restore_check && pg_restore -h postgres -U agentkernel -d agentkernel_restore_check /backups/agentkernel-dr-test.dump"
docker compose exec -T backup psql -h postgres -U agentkernel -d agentkernel_restore_check -Atc "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'"
```

Observed result: `restore=passed tables=25`. The disposable database and dump
were removed after verification. This was a same-host drill and does not prove
recovery from host or volume loss.
