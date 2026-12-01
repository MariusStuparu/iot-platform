# Suggested Commands & Tasks

## Build & Deploy (using justfile)
```bash
just bootstrap          # Apply namespace + secrets (first time)
just build-deploy api   # Build, push, deploy single service
just deploy-all         # Deploy all services in dependency order
just logs api           # View pod logs
just status            # Show pod/svc/pvc status
just build-push-db-multiarch  # Build db for arm64 + amd64
just typecheck          # Repo-wide gate — must stay at 0 errors
just test-lua           # Offline HC3 scene harnesses (fibaro/tests/)
```

## Kubernetes
```bash
kubectl -n iot get pods/svc/pvc
kubectl -n iot exec -it statefulset/timescaledb -- psql -U iot_admin -d iot_sensors
kubectl -n iot port-forward svc/api 8000:8000

# Cold storage lives on the OTHER cluster — --context default is required, not optional
kubectl --context default -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage
kubectl --context default -n iot exec statefulset/garage -- /garage status
curl -s http://192.168.0.150:61903/health
```

## Secrets
`k8s/secrets.yaml` and `ml/.env` are gitignored and **drift from the live Secret** — both have
held stale credentials before. Never `kubectl apply -f k8s/secrets.yaml` against the NAS cluster
(whose copy has drifted independently); patch key-by-key instead.

```bash
just check-secrets            # side-by-side local vs live (rpi5-server); report-only
just check-secrets default    # ... vs the NAS cluster
kubectl -n iot patch secret iot-secrets --type merge -p '{"stringData":{"KEY":"value"}}'
```

Run `just check-secrets` before any `just bootstrap` / `just secrets`, and after rotating a
credential — it is the only check that catches gitignored files rotting out of sync.

### Renaming an env var that a running pod reads
Order matters — doing this backwards puts pods in `CreateContainerConfigError`:
1. Patch the Secret **additively** (both old and new keys present).
2. Build + push the new image (`just build <app>` && `just push <app>`).
3. `just deploy <app>` — manifest now references the new keys, which already exist.
4. Verify from pod logs that the new names resolved.
5. Only then remove the old keys (`--type json`, `op: remove`).

## Database
```bash
# Connect to DB
kubectl -n iot exec -it statefulset/timescaledb -- psql -U iot_admin -d iot_sensors

# Create migration
cd api && alembic revision --autogenerate -m "description"

# Apply migrations
alembic upgrade head
```

## Testing & Development
- **Python 3.14** required
- **uv** for dependency management (monorepo dev deps in `pyproject.toml`)
- **structlog** for logging — always use contextual fields
- **No blocking I/O** — async/await throughout

## Completion Checklist
- [ ] All type hints present
- [ ] Parameterized queries (no string interpolation in SQL)
- [ ] structlog logging with event names and fields
- [ ] No blocking I/O (async functions)
- [ ] Code matches existing style in the service
- [ ] Tests pass locally
- [ ] Migrations created/applied if DB schema changes
