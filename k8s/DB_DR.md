# Database Disaster Recovery (DR)

The DR replica is a second TimescaleDB instance running on `qnap-k3s-q186b09436` (QNAP), synced once daily from the primary on `rpi5-server`. It is not in the live query path — it exists solely for
recovery if the Pi 5 fails.

## Cluster Contexts

The platform spans two independent k3s clusters, each with its own kubectl context:

| Context       | Node                  | Role                                                                 |
|---------------|-----------------------|----------------------------------------------------------------------|
| `rpi5-server` | Raspberry Pi 5        | Primary cluster — runs all platform services including `timescaledb` |
| `default`     | `qnap-k3s-q186b09436` | QNAP cluster — runs Garage and `timescaledb-dr`                      |

Always pass `--context` explicitly when targeting a specific cluster:

```bash
kubectl --context rpi5-server -n iot get pods
kubectl --context default -n iot get pods
```

The DR CronJob runs in the `default` context (QNAP) and connects to the primary over the LAN at `192.168.0.219:30801` (Pi 5 NodePort), since the two clusters have no shared network fabric.

## Components

| Resource         | Context       | Kind        | Node                  | Purpose                                             |
|------------------|---------------|-------------|-----------------------|-----------------------------------------------------|
| `timescaledb`    | `rpi5-server` | StatefulSet | `rpi5-server`         | Primary database                                    |
| `timescaledb-dr` | `default`     | StatefulSet | `qnap-k3s-q186b09436` | DR replica (idle, ClusterIP only)                   |
| `timescaledb-dr` | `default`     | Service     | —                     | ClusterIP:5432, no NodePort                         |
| `db-dr-sync`     | `default`     | CronJob     | any                   | Daily sync at 07:00 UTC (aligned with the archiver) |

## Deploy

The `db` image must be a multi-arch manifest (arm64 for the primary on `rpi5-server`, amd64 for the DR on QNAP). Build and push it before deploying:

```bash
just build-push-db-multiarch
just deploy-db-dr
```

`just deploy-db-dr` targets the `default` context. Or manually:

```bash
kubectl --context default apply -f k8s/db-dr.yaml
kubectl --context default apply -f k8s/db-dr-sync.yaml
kubectl --context default -n iot rollout status statefulset/timescaledb-dr
```

## Trigger a Manual Sync

The `db-dr-sync` CronJob is created during deploy and runs automatically at 07:00 UTC. To trigger an immediate sync outside of the schedule:

```bash
kubectl --context default -n iot create job --from=cronjob/db-dr-sync db-dr-sync-manual
kubectl --context default -n iot logs job/db-dr-sync-manual -f
```

Clean up the manual job after (the CronJob itself remains and continues to run on schedule):

```bash
kubectl --context default -n iot delete job db-dr-sync-manual
```

## Verify Sync Success

Compare row counts between primary and DR:

```bash
# Primary (rpi5-server context)
kubectl --context rpi5-server -n iot exec -it statefulset/timescaledb -- psql -U iot_admin -d iot_sensors -c "SELECT COUNT(*) FROM sensor_readings;"

# DR replica (default/QNAP context)
kubectl --context default -n iot exec -it statefulset/timescaledb-dr -- psql -U iot_admin -d iot_sensors -c "SELECT COUNT(*) FROM sensor_readings;"
```

Check the most recent reading on each to confirm recency:

```bash
# Primary
kubectl --context rpi5-server -n iot exec -it statefulset/timescaledb -- psql -U iot_admin -d iot_sensors -c "SELECT MAX(time) FROM sensor_readings;"

# DR replica
kubectl --context default -n iot exec -it statefulset/timescaledb-dr -- psql -U iot_admin -d iot_sensors -c "SELECT MAX(time) FROM sensor_readings;"
```

## Check Sync Job History

```bash
kubectl --context default -n iot get jobs | grep db-dr-sync
kubectl --context default -n iot describe cronjob db-dr-sync
```

View logs from the last scheduled run:

```bash
kubectl --context default -n iot logs -l job-name=$(kubectl --context default -n iot get jobs --sort-by=.metadata.creationTimestamp -o jsonpath='{.items[-1].metadata.name}' | grep db-dr-sync) --tail=50
```

## Disaster Recovery Procedure

If `rpi5-server` fails and you need to promote the DR replica:

1. **Access the DR replica** via port-forward from the QNAP context:

   ```bash
   kubectl --context default -n iot port-forward svc/timescaledb-dr 5432:5432
   ```

2. **Redirect services** to the DR replica. The ingester, API, and archiver all run in the `rpi5-server` context. Update `DATABASE_URL` / `POSTGRES_*` vars in `secrets.yaml` to point at the QNAP node
   IP + a new NodePort (add one to `db-dr.yaml`), then restart:

   ```bash
   kubectl --context rpi5-server apply -f k8s/secrets.yaml
   kubectl --context rpi5-server -n iot rollout restart deployment/api
   ```

3. **Verify ingestion resumes** by watching ingester logs:

   ```bash
   just logs ingester
   ```

4. **Note the data gap**: the DR replica is at most ~24 hours stale (last sync at 07:00 UTC). Cold storage in Garage is unaffected and remains accessible.

## Notes

- The DR replica uses `ClusterIP` only — it receives no live traffic during normal operation.
- `concurrencyPolicy: Forbid` on the CronJob prevents overlapping sync runs.
- The sync is a full `pg_dump` / `pg_restore` (not incremental). With 30 days of sensor data this is expected to take a few minutes.
- TimescaleDB's `timescaledb_pre_restore()` / `timescaledb_post_restore()` calls are required to correctly restore hypertables and continuous aggregates.
- The sync runs at 07:00 UTC, aligned with the archiver, so the NAS (which hosts both Garage and the DR replica) only needs to be powered on for a single short daily window. The two jobs are
  independent: the archiver exports data that is already `ARCHIVE_AFTER_DAYS` old (default 25 days), so it does not depend on the sync running first.
